"""Control plane + orchestrator control integration (v2.1, rfc-v2.1 §6-§7)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from helpers import FakeStrataServer, make_env, make_orchestrator, project_with_policy

from ape.app.control import ControlPlane
from ape.domain.fsm import TaskState
from ape.app.intake import create_project
from ape.domain.policy import Policy
from ape.infra.store import Store


class TestControlPlane(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        env = make_env(self.tmp / "env")
        self.store = env["store"]
        self.ctl = ControlPlane(self.store)
        self.project = create_project(self.store, Policy(self.store),
                                      "demo", "obj", str(env["workspace"]))
        self.pid = self.project["id"]

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_command_records_desired_and_history(self):
        state = self.ctl.command(self.pid, "start", source="cli")
        self.assertEqual(state["desired_state"], "run")
        self.assertEqual(state["generation"], 1)
        events = self.store.recent_events(self.pid, limit=5)
        kinds = [e["kind"] for e in events]
        self.assertIn("command", kinds)
        cmd = [e for e in events if e["kind"] == "command"][0]
        self.assertEqual(cmd["payload"]["command"], "start")
        self.assertEqual(cmd["payload"]["source"], "cli")

    def test_conflict_last_write_wins_with_history(self):
        self.ctl.command(self.pid, "start", source="web")
        self.ctl.command(self.pid, "pause", source="cli")
        state = self.ctl.state(self.pid)
        self.assertEqual(state["desired_state"], "paused")
        self.assertEqual(state["generation"], 2)
        commands = [e for e in self.store.recent_events(self.pid, limit=10)
                    if e["kind"] == "command"]
        self.assertEqual([e["payload"]["command"] for e in commands],
                         ["start", "pause"])

    def test_unknown_command_rejected(self):
        with self.assertRaises(KeyError):
            self.ctl.command(self.pid, "restart")

    def test_idle_consumes(self):
        self.ctl.command(self.pid, "pause")
        self.ctl.idle(self.pid, "applied paused")
        self.assertEqual(self.ctl.desired(self.pid), "idle")

    def test_state_persists_across_connections(self):
        self.ctl.command(self.pid, "stop", reason="cancel")
        store2 = Store(self.tmp / "env" / "data" / "ape.db")
        state = ControlPlane(store2).state(self.pid)
        self.assertEqual(state["desired_state"], "stopped")
        self.assertEqual(state["reason"], "cancel")
        store2.close()


class TestOrchestratorControl(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = FakeStrataServer().start()
        self._envs = []

    def tearDown(self):
        self.server.stop()
        for e in self._envs:
            e["store"].close()
        self._tmp.cleanup()

    def env(self, **files) -> dict:
        env = make_env(self.tmp / f"env{len(self._envs)}",
                       workspace_files=files or {"README.md": "# p\n"})
        self._envs.append(env)
        return env

    def orch(self, env: dict, **overrides):
        return make_orchestrator(env, self.server, **overrides)

    def test_pause_applies_between_tasks(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        pid = project["id"]
        ctl = ControlPlane(env["store"])
        ctl.command(pid, "pause", reason="operator pause")
        result = orch.run(pid)
        self.assertEqual(result["control"], "paused")
        store = env["store"]
        self.assertEqual(store.get_project(pid)["status"], "paused")
        self.assertEqual(ctl.desired(pid), "idle")
        applied = [e for e in store.recent_events(pid, limit=10)
                   if e["kind"] == "control_applied"]
        self.assertEqual(len(applied), 1)
        self.assertEqual(applied[0]["payload"]["desired"], "paused")
        # nothing executed: no strata calls, task still pending/ready
        self.assertEqual(self.server.calls, [])
        task = store.list_tasks(pid)[0]
        self.assertNotEqual(task["status"], TaskState.COMPLETED.value)

    def test_stop_leaves_task_recoverable(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        pid = project["id"]
        ctl = ControlPlane(env["store"])
        ctl.command(pid, "stop", reason="operator stop")
        result = orch.run(pid)
        self.assertEqual(result["control"], "stopped")
        store = env["store"]
        self.assertEqual(store.get_project(pid)["status"], "stopped")
        task = store.list_tasks(pid)[0]
        # safe cancellation: task state preserved, not CANCELLED/COMPLETED
        self.assertIn(task["status"], ("PENDING", "READY"))

    def test_pause_checkpoints_in_flight_task(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        pid = project["id"]
        store = env["store"]
        task = store.list_tasks(pid)[0]
        store.transition(task["id"], TaskState.READY, "test setup")
        store.transition(task["id"], TaskState.RUNNING, "test setup: in flight")
        ctl = ControlPlane(store)
        ctl.command(pid, "pause")
        result = orch.run(pid)
        self.assertEqual(result["control"], "paused")
        ck = store.last_checkpoint(pid, task["id"])
        self.assertIsNotNone(ck)
        self.assertEqual(ck["reason"], "pause checkpoint")
        # task kept its state (recoverable), lock released
        fresh = store.get_task(task["id"])
        self.assertEqual(fresh["status"], TaskState.RUNNING.value)

    def test_resume_recovers_interrupted_task(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        pid = project["id"]
        store = env["store"]
        task = store.list_tasks(pid)[0]
        store.transition(task["id"], TaskState.READY, "test setup")
        store.transition(task["id"], TaskState.RUNNING, "interrupted mid-run")
        ctl = ControlPlane(store)
        ctl.command(pid, "start", source="cli")
        self.server.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "inspected repo"},
        )
        result = orch.run(pid)
        self.assertEqual(result["control"], "")
        fresh = store.get_task(task["id"])
        self.assertEqual(fresh["status"], TaskState.COMPLETED.value)
        self.assertEqual(store.get_project(pid)["status"], "completed")

    def test_conflicting_start_and_pause_converge(self):
        """Two interfaces issue start then pause; last write wins and both
        commands stay in history."""
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        pid = project["id"]
        store = env["store"]
        ctl_web = ControlPlane(store)
        ctl_cli = ControlPlane(store)
        ctl_web.command(pid, "start", source="web")
        ctl_cli.command(pid, "pause", source="cli")
        self.assertEqual(ctl_web.desired(pid), "paused")
        result = orch.run(pid)
        self.assertEqual(result["control"], "paused")
        commands = [e["payload"]["command"] for e in store.recent_events(pid, limit=10)
                    if e["kind"] == "command"]
        self.assertEqual(commands, ["start", "pause"])


if __name__ == "__main__":
    unittest.main()