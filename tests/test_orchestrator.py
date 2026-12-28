"""Orchestrator integration tests: intake, happy path, lifecycle, handoff."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import FakeStrataServer, make_env, make_orchestrator, project_with_policy

from ape.app.convlifecycle import ConversationLifecycle
from ape.app.intake import create_project, detect_toolchain
from ape.infra.lockfile import LockFile
from ape.infra.store import Store


class BaseOrchTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = FakeStrataServer().start()
        self._envs = []

    def tearDown(self):
        self.server.stop()
        for e in self._envs:
            e["store"].close()
        for extra in getattr(self, "_extra_stores", []):
            extra.close()
        self._tmp.cleanup()

    def env(self, **files) -> dict:
        env = make_env(self.tmp / f"env{len(self._envs)}",
                       workspace_files=files or {"README.md": "# p\n"})
        self._envs.append(env)
        return env

    def orch(self, env: dict, **overrides):
        return make_orchestrator(env, self.server, **overrides)


class TestIntake(BaseOrchTest):
    def test_create_project(self):
        env = self.env(**{"main.py": "print('hi')\n"})
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        store: Store = env["store"]
        self.assertEqual(store.count_tasks(project["id"]), 1)
        tasks = store.list_tasks(project["id"])
        self.assertEqual(tasks[0]["role"], "architect")
        self.assertEqual(tasks[0]["status"], "PENDING")
        reqs = store.list_requirements(project["id"])
        kinds = [r["kind"] for r in reqs]
        self.assertIn("requirement", kinds)
        self.assertIn("acceptance", kinds)
        self.assertEqual(store.get_project(project["id"])["status"], "active")
        # git baseline exists
        self.assertTrue((env["workspace"] / ".git").exists())

    def test_toolchain_detection(self):
        env = self.env(**{"go.mod": "module x\n", "main.go": "package main\n"})
        self.assertIn("go", detect_toolchain(env["workspace"]))
        env2 = self.env(**{"package.json": "{}"})
        self.assertIn("node", detect_toolchain(env2["workspace"]))

    def test_policy_snapshot_persisted(self):
        env = self.env()
        orch = self.orch(env, max_model_calls_per_task=3)
        project = project_with_policy(orch, "demo", "obj", env["workspace"],
                                      max_model_calls_per_task=3)
        limits = orch.policy.limits(project["id"])
        self.assertEqual(limits["max_model_calls_per_task"], 3)
        # survives a fresh Store connection (persistence)
        store2 = Store(env["data_dir"] / "ape.db")
        self.assertEqual(store2.get_policy(project["id"])
                         ["max_model_calls_per_task"], 3)
        store2.close()


class TestHappyPath(BaseOrchTest):
    def test_full_lifecycle(self):
        """Architect task: run a command, claim complete -> COMPLETED."""
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        pid = project["id"]
        self.server.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "inspected repo"},
        )
        result = orch.run(pid)
        store: Store = env["store"]
        task = store.list_tasks(pid)[0]
        self.assertEqual(task["status"], "COMPLETED",
                         store.recent_events(pid, task["id"], 50))
        self.assertEqual(result["project_status"], "completed")
        # evidence exists
        self.assertTrue(store.has_passing_evidence(task["id"], "test_run"))
        self.assertTrue(store.has_passing_evidence(task["id"], "review"))
        self.assertTrue(store.has_passing_evidence(task["id"], "verification"))
        # inference logged
        usage = store.inference_usage(pid)
        self.assertEqual(usage["calls"], 2)
        # transitions logged
        states = [t["to_state"] for t in store.transitions(task["id"])]
        self.assertIn("READY", states)
        self.assertIn("RUNNING", states)
        self.assertIn("TESTING", states)
        self.assertIn("REVIEWING", states)
        self.assertIn("VERIFYING", states)
        self.assertIn("COMPLETED", states)

    def test_decompose_then_children(self):
        """Architect decomposes; children execute; project completes."""
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "Build a demo",
                                      env["workspace"])
        pid = project["id"]
        self.server.queue(
            # architect
            {"action": "decompose", "tasks": [
                {"title": "Build core", "role": "developer",
                 "expected_outcome": "core module exists"},
                {"title": "Build cli", "role": "developer",
                 "expected_outcome": "cli exists", "depends_on": ["Build core"]},
            ]},
            {"action": "claim_complete", "summary": "decomposed"},
            # child 1
            {"action": "write_file", "path": "core.py", "content": "X = 1\n"},
            {"action": "claim_complete", "summary": "core done"},
            # child 2
            {"action": "write_file", "path": "cli.py", "content": "Y = 2\n"},
            {"action": "claim_complete", "summary": "cli done"},
        )
        result = orch.run(pid)
        store: Store = env["store"]
        tasks = {t["title"]: t for t in store.list_tasks(pid)}
        self.assertEqual(tasks["Build core"]["status"], "COMPLETED")
        self.assertEqual(tasks["Build cli"]["status"], "COMPLETED")
        self.assertEqual(result["project_status"], "completed")
        self.assertTrue((env["workspace"] / "core.py").exists())
        self.assertTrue((env["workspace"] / "cli.py").exists())
        # dependency edge recorded
        cli_task = tasks["Build cli"]
        self.assertIn(tasks["Build core"]["id"], store.task_deps(cli_task["id"]))

    def test_checkpoints_created(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "obj", env["workspace"])
        pid = project["id"]
        self.server.queue(
            {"action": "write_file", "path": "a.txt", "content": "x"},
            {"action": "claim_complete", "summary": "done"},
        )
        orch.run(pid)
        store: Store = env["store"]
        cps = store.conn.execute("SELECT * FROM checkpoints").fetchall()
        self.assertGreaterEqual(len(cps), 1)


class TestErrorContainment(BaseOrchTest):
    """Pilot defect: read_file of a missing file raised FileNotFoundError
    through the agent loop and killed the orchestrator mid-task."""

    def test_missing_read_does_not_kill(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "obj", env["workspace"])
        pid = project["id"]
        self.server.queue(
            {"action": "read_file", "path": "nope.txt"},
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "ok"},
        )
        orch.run(pid)
        store: Store = env["store"]
        task = store.list_tasks(pid)[0]
        self.assertEqual(task["status"], "COMPLETED")
        events = store.recent_events(pid, task["id"], limit=100)
        self.assertTrue(any(e["kind"] == "action:read_file"
                            and "FILE_NOT_FOUND" in str(e["payload"])
                            for e in events),
                        "missing-file read must produce feedback, not a crash")


class TestConversationLifecycle(BaseOrchTest):
    def test_handoff_and_recover(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "obj", env["workspace"])
        pid = project["id"]
        lc = ConversationLifecycle(env["store"])
        cid = lc.handoff(pid)
        conv = env["store"].latest_conversation(pid)
        self.assertEqual(conv["id"], cid)
        info = lc.recover(pid)
        self.assertEqual(info["project"]["id"], pid)
        self.assertIsNotNone(info["conversation"])

    def test_handoff_during_execution(self):
        env = self.env()
        orch = self.orch(env)
        project = project_with_policy(orch, "demo", "obj", env["workspace"])
        pid = project["id"]
        self.server.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "done"},
        )
        orch.run(pid)
        lc = ConversationLifecycle(env["store"])
        lc.handoff(pid)
        info = lc.recover(pid)
        self.assertEqual(info["task_counts"].get("COMPLETED"), 1)


if __name__ == "__main__":
    unittest.main()
