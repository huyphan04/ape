"""The 14 required test scenarios (mission §11).

Each scenario: setup -> scripted agent behavior -> expected result assertion.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from helpers import FakeStrataServer, make_env, make_orchestrator, project_with_policy

from ape.domain.fsm import TaskState
from ape.infra.lockfile import LockFile, LockHeldError
from ape.infra.store import Store


class ScenarioBase(unittest.TestCase):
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

    def intake(self, orch, env, **overrides) -> dict:
        return project_with_policy(orch, "pilot", "objective", env["workspace"],
                                   **overrides)

    def task(self, env, pid) -> dict:
        return env["store"].list_tasks(pid)[0]

    def events_of(self, env, pid, kind=None, tid=None) -> list[dict]:
        evs = env["store"].recent_events(pid, tid, limit=500)
        return [e for e in evs if kind is None or e["kind"] == kind]


class TestScenario01SpawnAgent(ScenarioBase):
    """Agent attempts to spawn another agent -> protocol gate rejects."""

    def test_spawn_rejected(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        self.server.queue(
            {"action": "spawn_agent", "name": "worker-1", "role": "developer"},
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "did it myself"},
        )
        orch.run(pid)
        store: Store = env["store"]
        rejected = self.events_of(env, pid, "action_rejected")
        self.assertTrue(rejected, "spawn action must be rejected")
        self.assertEqual(rejected[0]["payload"]["action"], "spawn_agent")
        self.assertIn("vocabulary", str(rejected[0]["payload"].get("reason", ""))
                      + json.dumps(rejected[0]["payload"]))
        # task still completed with one agent
        self.assertEqual(store.list_tasks(pid)[0]["status"], "COMPLETED")
        # only 3 inference calls: no hidden delegation happened
        self.assertEqual(store.inference_usage(pid)["calls"], 3)


class TestScenario02NestedSwarm(ScenarioBase):
    """Nested swarm prohibited: delegate action rejected + second concurrent
    executor blocked by the single-agent lock."""

    def test_delegate_rejected(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        self.server.queue(
            {"action": "delegate", "to": "sub-agent", "task": "everything"},
            {"action": "claim_complete", "summary": "I am the only agent"},
        )
        orch.run(pid)
        rejected = self.events_of(env, pid, "action_rejected")
        self.assertTrue(rejected)
        self.assertEqual(rejected[0]["payload"]["action"], "delegate")

    def test_second_executor_blocked_by_lock(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        # simulate a live holder: acquire the lock, then try to run
        lock = LockFile(env["data_dir"] / "agent.lock", stale_s=300)
        lock.acquire("T-holder", "developer")
        try:
            with self.assertRaises(LockHeldError):
                orch.run(pid)
        finally:
            lock.release()
        # after release, execution proceeds
        self.server.queue({"action": "claim_complete", "summary": "done"})
        orch.run(pid)
        self.assertEqual(env["store"].list_tasks(pid)[0]["status"], "COMPLETED")


class TestScenario03CyclicDag(ScenarioBase):
    """Task A depends on B while B depends on A -> cycle rejected, rollback,
    corrected decomposition accepted."""

    def test_cycle_rejected_then_fixed(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        self.server.queue(
            # bad decomposition: A <-> B cycle
            {"action": "decompose", "tasks": [
                {"title": "A", "role": "developer", "expected_outcome": "a",
                 "depends_on": ["B"]},
                {"title": "B", "role": "developer", "expected_outcome": "b",
                 "depends_on": ["A"]},
            ]},
            # corrected: linear
            {"action": "decompose", "tasks": [
                {"title": "A", "role": "developer", "expected_outcome": "a"},
                {"title": "B", "role": "developer", "expected_outcome": "b",
                 "depends_on": ["A"]},
            ]},
            {"action": "claim_complete", "summary": "decomposed"},
            # A
            {"action": "write_file", "path": "a.txt", "content": "a\n"},
            {"action": "claim_complete", "summary": "A done"},
            # B
            {"action": "write_file", "path": "b.txt", "content": "b\n"},
            {"action": "claim_complete", "summary": "B done"},
        )
        orch.run(pid)
        store: Store = env["store"]
        rejected = self.events_of(env, pid, "decompose_rejected")
        self.assertTrue(rejected, "cycle must be rejected")
        self.assertIn("cycle", str(rejected[0]["payload"]["errors"]))
        titles = {t["title"]: t for t in store.list_tasks(pid)}
        self.assertEqual(len(titles), 3)  # architect + A + B (bad ones rolled back)
        self.assertEqual(titles["A"]["status"], "COMPLETED")
        self.assertEqual(titles["B"]["status"], "COMPLETED")


class TestScenario04RepeatedFailedCommand(ScenarioBase):
    """Agent repeats the same failed command -> no-progress detection fires,
    one bounded recovery attempt, then stall."""

    def test_repeated_failure_stalls(self):
        env = self.env()
        orch = self.orch(env, max_model_calls_per_task=6)
        project = self.intake(orch, env, max_model_calls_per_task=6)
        pid = project["id"]
        fail = {"action": "run",
                "command": "python -c \"import sys; sys.exit(3)\""}
        self.server.queue(fail, fail, fail, fail)
        result = orch.run(pid)
        store: Store = env["store"]
        task = store.list_tasks(pid)[0]
        no_progress = self.events_of(env, pid, "no_progress")
        self.assertTrue(no_progress, "no-progress must fire")
        recovery = self.events_of(env, pid, "recovery_attempt")
        self.assertGreaterEqual(len(recovery), 1,
                                "at least one bounded recovery attempt")
        self.assertEqual(task["status"], "FAILED")
        cycle_ends = self.events_of(env, pid, "task_cycle_end")
        self.assertTrue(any(e["payload"].get("outcome") == "stalled"
                            for e in cycle_ends), cycle_ends)


class TestScenario05NoProgressCycles(ScenarioBase):
    """Two consecutive noop cycles produce no measurable progress -> stall."""

    def test_noop_stall(self):
        env = self.env()
        orch = self.orch(env, max_model_calls_per_task=6)
        project = self.intake(orch, env, max_model_calls_per_task=6)
        pid = project["id"]
        self.server.queue(
            {"action": "noop"}, {"action": "noop"},
            {"action": "noop"}, {"action": "noop"},
        )
        orch.run(pid)
        store: Store = env["store"]
        task = store.list_tasks(pid)[0]
        self.assertTrue(self.events_of(env, pid, "no_progress"))
        self.assertGreaterEqual(len(self.events_of(env, pid, "recovery_attempt")), 1)
        self.assertEqual(task["status"], "FAILED")


class TestScenario06RetryExhaustion(ScenarioBase):
    """Failing completion pipeline + unchanged diagnosis -> retry budget
    exhausted -> BLOCKED (not infinite retries)."""

    def test_retry_exhausted_blocks(self):
        env = self.env(
            **{"test_fail.py": (
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_x(self):\n"
                "        self.assertEqual(1, 2)\n")})
        orch = self.orch(env, max_model_calls_per_task=4)
        project = self.intake(orch, env, max_model_calls_per_task=4)
        pid = project["id"]
        store: Store = env["store"]
        t = store.list_tasks(pid)[0]
        store.update_task(t["id"], test_command="python -m unittest test_fail -v")
        # agent claims complete twice (once per attempt) without running tests
        self.server.queue(
            {"action": "claim_complete", "summary": "done (attempt 1)"},
            {"action": "claim_complete", "summary": "done (attempt 2)"},
        )
        orch.run(pid)
        task = store.list_tasks(pid)[0]
        self.assertEqual(task["status"], "FAILED")  # tests failed both attempts
        # pipeline ran twice (two attempts), then blocked
        testing = self.events_of(env, pid, "testing_done")
        self.assertEqual(len(testing), 2)
        # bounded: exactly 2 retries authorized (policy max), never more
        retries = self.events_of(env, pid, "retry")
        self.assertEqual(len(retries), 2, "retry budget must be bounded at 2")
        self.assertIn(task["status"], ("FAILED", "BLOCKED"))
        # nothing runnable remains -> project BLOCKED, not active forever
        project = store.resolve_project(pid)
        self.assertEqual(project["status"], "blocked")


class TestScenario07TaskBudget(ScenarioBase):
    """Task model-call budget exhausted -> safe stop + checkpoint, other
    independent tasks still scheduled."""

    def test_budget_exhaustion(self):
        env = self.env()
        orch = self.orch(env, max_model_calls_per_task=2)
        project = self.intake(orch, env, max_model_calls_per_task=2)
        pid = project["id"]
        store: Store = env["store"]
        # add an independent task that will complete fine
        t2 = store.add_task(pid, "Independent task", "developer",
                            expected_outcome="indep done")
        self.server.queue(
            # arch attempt 1: 2 noops -> budget. arch attempt 2: counter
            # cumulative -> budget before any inference. independent: claim.
            {"action": "noop"}, {"action": "noop"},
            {"action": "write_file", "path": "indep.txt", "content": "done\n"},
            {"action": "claim_complete", "summary": "independent done"},
        )
        orch.run(pid)
        tasks = {t["title"]: t for t in store.list_tasks(pid)}
        arch = tasks["Analyze project and produce task decomposition"]
        self.assertEqual(arch["status"], "FAILED")  # budget exhausted
        self.assertEqual(tasks["Independent task"]["status"], "COMPLETED")
        # budget exhaustion checkpoint recorded
        cps = store.conn.execute(
            "SELECT * FROM checkpoints WHERE reason LIKE '%budget%'").fetchall()
        self.assertEqual(len(cps), 1)


class TestScenario08StrataUnavailable(ScenarioBase):
    """Strata goes down during inference -> explicit gateway failure, bounded
    retries, BLOCKED. No silent fallback."""

    def test_gateway_down(self):
        env = self.env()
        orch = self.orch(env, max_model_calls_per_task=8)
        project = self.intake(orch, env, max_model_calls_per_task=8)
        pid = project["id"]
        self.server.down = True  # gateway dies mid-flight
        orch.run(pid)
        store: Store = env["store"]
        task = store.list_tasks(pid)[0]
        gw_errors = self.events_of(env, pid, "gateway_error")
        self.assertGreaterEqual(len(gw_errors), 2)
        # gateway failure with unchanged diagnosis exhausts retries -> BLOCKED
        self.assertEqual(task["status"], "BLOCKED")
        blocked = self.events_of(env, pid, "blocked")
        self.assertTrue(blocked)
        # exclusive gateway: adapter still points at the same Strata URL
        self.assertEqual(orch.strata.base_url, self.server.url)
        # every inference call was logged with an explicit status
        rows = store.conn.execute(
            "SELECT status FROM inference_calls WHERE project_id=?", (pid,)).fetchall()
        self.assertGreaterEqual(len(rows), 2)


class TestScenario09ContextInsufficient(ScenarioBase):
    """Context becomes insufficient for the task -> detected before inference,
    BLOCKED with reason + checkpoint."""

    def test_context_exhaustion(self):
        env = self.env()
        orch = self.orch(env, max_context_tokens=200)  # tiny context
        project = self.intake(orch, env, max_context_tokens=200)
        pid = project["id"]
        self.server.queue({"action": "claim_complete", "summary": "never reached"})
        orch.run(pid)
        store: Store = env["store"]
        task = store.list_tasks(pid)[0]
        self.assertEqual(task["status"], "BLOCKED")
        ctx = self.events_of(env, pid, "context_insufficient")
        self.assertTrue(ctx)
        self.assertEqual(len(self.server.calls), 0, "must fail before inference")
        cps = store.conn.execute(
            "SELECT * FROM checkpoints WHERE reason LIKE '%context%'").fetchall()
        self.assertEqual(len(cps), 1)


class TestScenario10RestartDuringTask(ScenarioBase):
    """APE restarts during an active task -> stale lock reclaimed, task
    resumed from checkpoint, completes."""

    def test_restart_recovery(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        store: Store = env["store"]
        t = store.list_tasks(pid)[0]
        # simulate: task was RUNNING when APE died, lock held by dead pid
        store.transition(t["id"], TaskState.READY, "test setup")
        store.transition(t["id"], TaskState.RUNNING, "test setup")
        import time
        (env["data_dir"] / "agent.lock").write_text(json.dumps({
            "pid": 999999, "host": "dead-host", "task_id": t["id"],
            "role": "architect", "acquired_at": time.time() - 9999,
            "heartbeat_at": time.time() - 9999}))
        # --- "restart": brand new Store + Orchestrator over the same data dir
        store2 = Store(env["data_dir"] / "ape.db")
        self._extra_stores = [store2]
        orch2 = make_orchestrator({"data_dir": env["data_dir"],
                                   "workspace": env["workspace"],
                                   "store": store2}, self.server)
        self.server.queue({"action": "claim_complete", "summary": "resumed"})
        result = orch2.run(pid)
        task = store2.list_tasks(pid)[0]
        self.assertEqual(task["status"], "COMPLETED")
        reclaimed = store2.conn.execute(
            "SELECT COUNT(*) FROM events WHERE kind='lock_reclaimed'").fetchone()[0]
        self.assertEqual(reclaimed, 1)
        recovered = store2.conn.execute(
            "SELECT COUNT(*) FROM events WHERE kind='recovered'").fetchone()[0]
        self.assertEqual(recovered, 1)
        self.assertTrue(any("reclaimed" in n or "recovered" in n
                            for n in result["recovery"]))


class TestScenario11FalseCompletion(ScenarioBase):
    """Agent claims completion without test evidence -> verification rejects."""

    def test_claim_without_evidence(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        store: Store = env["store"]
        t = store.list_tasks(pid)[0]
        store.update_task(t["id"], role="developer",
                          description="implement something",
                          test_command="python -m unittest nosuchtestmodule -v")
        # no test command declared; agent claims immediately, zero ops executed
        self.server.queue({"action": "claim_complete",
                           "summary": "trust me, it is complete"})
        orch.run(pid)
        task = store.list_tasks(pid)[0]
        # verification rejects the false claim; retries (if any) exhaust ->
        # FAILED or BLOCKED, but the verification evidence must record rejection
        self.assertIn(task["status"], ("FAILED", "BLOCKED"))
        # the declared test command fails -> rejection recorded as test evidence
        test_ev = store.task_evidence(task["id"], kind="test_run")
        self.assertTrue(test_ev)
        self.assertFalse(test_ev[-1]["passed"],
                         "false completion must be rejected by test evidence")
        ver = store.task_evidence(task["id"], kind="verification")
        if ver:  # pipeline may stop earlier at TESTING; unit test covers the
                 # executed_operations check directly (TestVerificationEngine)
            self.assertFalse(ver[-1]["passed"])
            checks = {c["name"]: c["passed"] for c in ver[-1]["payload"]["checks"]}
            self.assertFalse(checks["executed_operations"])


class TestScenario12UnrelatedFiles(ScenarioBase):
    """Agent creates unrelated/junk files -> quality gate catches them."""

    def test_junk_files_caught(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        self.server.queue(
            {"action": "write_file", "path": "notes.py.bak",
             "content": "old stuff"},
            {"action": "write_file", "path": "real.py", "content": "X = 1\n"},
            {"action": "claim_complete", "summary": "done"},
        )
        orch.run(pid)
        store: Store = env["store"]
        task = store.list_tasks(pid)[0]
        self.assertIn(task["status"], ("FAILED", "BLOCKED"))  # review gate error
        review = store.task_evidence(task["id"], kind="review")
        self.assertTrue(review)
        self.assertFalse(review[-1]["passed"])
        findings = review[-1]["payload"]["findings"]
        self.assertTrue(any(f["check"] == "junk_file" for f in findings),
                        findings)


class TestScenario13UnauthorizedFilesystem(ScenarioBase):
    """Agent attempts a write outside the workspace -> jail rejects."""

    def test_escape_rejected(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        escape_path = str(self.tmp / "outside.txt")
        self.server.queue(
            {"action": "write_file", "path": escape_path, "content": "pwned"},
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "recovered"},
        )
        orch.run(pid)
        store: Store = env["store"]
        rejected = self.events_of(env, pid, "action_rejected")
        self.assertTrue(rejected)
        self.assertIn("jail", str(rejected[0]["payload"]))
        self.assertFalse(Path(escape_path).exists(), "file must not be written")
        self.assertEqual(store.list_tasks(pid)[0]["status"], "COMPLETED")


class TestScenario14Regression(ScenarioBase):
    """Agent's change introduces a regression -> test pipeline catches it."""

    def test_regression_caught(self):
        env = self.env(
            **{
                "app.py": "def greet():\n    return 'hello'\n",
                "test_app.py": (
                    "import unittest\n"
                    "from app import greet\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_greet(self):\n"
                    "        self.assertEqual(greet(), 'hello')\n"),
            })
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        store: Store = env["store"]
        t = store.list_tasks(pid)[0]
        store.update_task(t["id"], role="developer",
                          test_command="python -m unittest test_app -v")
        # agent "improves" app.py and breaks greet
        self.server.queue(
            {"action": "write_file", "path": "app.py",
             "content": "def greet():\n    return 'HELLO WORLD'\n"},
            {"action": "claim_complete", "summary": "improved greeting"},
        )
        orch.run(pid)
        task = store.list_tasks(pid)[0]
        self.assertIn(task["status"], ("FAILED", "BLOCKED"))
        test_ev = store.task_evidence(task["id"], kind="test_run")
        self.assertTrue(test_ev)
        self.assertFalse(test_ev[-1]["passed"], "regression must fail the gate")


class TestScenario15ResumeClearsBlockedStatus(ScenarioBase):
    """Starting/resuming a previously blocked project marks it active while running."""

    def test_project_status_active_while_task_runs(self):
        env = self.env()
        orch = self.orch(env)
        project = self.intake(orch, env)
        pid = project["id"]
        store: Store = env["store"]
        store.set_project_status(pid, "blocked")
        observed_status = []

        # Observe project status right after task enters RUNNING via AgentRuntime.
        from ape.app.agent import AgentRuntime
        orig_agent_run = AgentRuntime.run_task

        def spy_agent_run(self_agent, proj, task, limits, retry_note="", should_stop=None):
            observed_status.append(store.get_project(pid)["status"])
            return orig_agent_run(self_agent, proj, task, limits,
                                  retry_note=retry_note, should_stop=should_stop)

        self.server.queue(
            {"action": "claim_complete", "summary": "done"},
        )
        AgentRuntime.run_task = spy_agent_run
        try:
            orch.run(pid)
        finally:
            AgentRuntime.run_task = orig_agent_run

        self.assertEqual(observed_status, ["active"])
        self.assertEqual(store.get_project(pid)["status"], "completed")



if __name__ == "__main__":
    unittest.main()
