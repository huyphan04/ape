"""Anti-recursion + anti-slop + verification engine unit tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from helpers import git, make_env

from ape.app import antislop
from ape.domain.antirecursion import (NoProgressTracker, RetryBudget,
                               action_fingerprint, failure_signature)
from ape.infra.execeng import ExecutionEngine
from ape.domain.policy import Policy
from ape.infra.store import Store
from ape.app.verify import VerificationEngine


class TestFailureSignature(unittest.TestCase):
    def test_stable(self):
        a = {"action": "run", "command": "go build ./..."}
        b = {"action": "run", "command": "go build ./..."}
        self.assertEqual(failure_signature("developer", a),
                         failure_signature("developer", b))

    def test_command_change(self):
        a = {"action": "run", "command": "go build ./..."}
        b = {"action": "run", "command": "go test ./..."}
        self.assertNotEqual(failure_signature("developer", a),
                            failure_signature("developer", b))

    def test_kind_change(self):
        a = {"action": "run", "command": "x"}
        b = {"action": "read_file", "path": "x"}
        self.assertNotEqual(failure_signature("developer", a),
                            failure_signature("developer", b))


class TestRetryBudget(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        env = make_env(Path(self._tmp.name) / "ws", git_init=False)
        self.env = env
        self.store: Store = env["store"]
        project = self.store.create_project("p", "obj", str(env["workspace"]))
        self.pid = project["id"]
        task = self.store.add_task(self.pid, "t", "developer",
                                   expected_outcome="x")
        self.tid = task["id"]

    def tearDown(self):
        self.env["store"].close()
        self._tmp.cleanup()

    def test_first_attempt_allowed(self):
        rb = RetryBudget(self.store, self.pid, self.tid, 2)
        ok, why = rb.authorize("sig1", "diagnosis A")
        self.assertTrue(ok)

    def test_two_retries_then_exhausted(self):
        rb = RetryBudget(self.store, self.pid, self.tid, 2)
        sig = "sig1"
        rb.record_failure(sig, "diagnosis A")  # failure 1
        ok, _ = rb.authorize(sig, "diagnosis B")  # retry 1 justified (changed)
        self.assertTrue(ok)
        rb.record_failure(sig, "diagnosis B")  # failure 2
        ok, _ = rb.authorize(sig, "diagnosis C")  # retry 2 justified
        self.assertTrue(ok)
        rb.record_failure(sig, "diagnosis C")  # failure 3
        ok, why = rb.authorize(sig, "diagnosis D")  # retry 3 -> exhausted
        self.assertFalse(ok)
        self.assertIn("exhausted", why)

    def test_unjustified_retry_rejected(self):
        rb = RetryBudget(self.store, self.pid, self.tid, 2)
        rb.record_failure("sig1", "same diagnosis")
        ok, why = rb.authorize("sig1", "same diagnosis")  # unchanged diagnosis
        self.assertFalse(ok)
        self.assertIn("unjustified", why)


class TestNoProgressTracker(unittest.TestCase):
    def test_two_identical_cycles_stall(self):
        t = NoProgressTracker(2)
        self.assertFalse(t.record("fp1"))
        self.assertTrue(t.record("fp1"))

    def test_change_resets(self):
        t = NoProgressTracker(2)
        t.record("fp1")
        self.assertFalse(t.record("fp2"))
        self.assertFalse(t.record("fp3"))

    def test_threshold_three(self):
        t = NoProgressTracker(3)
        self.assertFalse(t.record("fp1"))
        self.assertFalse(t.record("fp1"))
        self.assertTrue(t.record("fp1"))

    def test_repeat_reads_distinct_and_read_only_streak_stalls(self):
        """Distinct read_file paths keep distinct fingerprints (so alternating
        targeted reads are distinguishable), while NoProgressTracker still
        catches a read-only loop via read_only_streak when diff/tests stall."""
        a = action_fingerprint({"action": "read_file",
                                "path": "internal/task/task.go"})
        b = action_fingerprint({"action": "read_file",
                                "path": "internal/task/sqlite.go"})
        self.assertNotEqual(a, b)
        t = NoProgressTracker(2)
        stalled = False
        for i in range(5):
            fp = action_fingerprint({"action": "read_file",
                                     "path": f"file_{i}.go"})
            stalled = t.record(fp, diff_hash="d0", test_state="t0")
        self.assertTrue(stalled)

    def test_run_commands_stay_distinct(self):
        """Distinct run commands (e.g. go build -> go test) keep distinct
        fingerprints so alternating build/test cycles do not stall."""
        a = action_fingerprint({"action": "run", "command": "go build ./..."})
        b = action_fingerprint({"action": "run", "command": "go test ./..."})
        self.assertNotEqual(a, b)
        t = NoProgressTracker(2)
        self.assertFalse(t.record(a))
        self.assertFalse(t.record(b))
        self.assertFalse(t.record(a))

    def test_write_file_targets_stay_distinct(self):
        """write_file keeps a per-target digest: two different files are two
        fingerprints, so real multi-file progress never stalls."""
        a = action_fingerprint({"action": "write_file", "path": "a.go",
                                "content": "package a"})
        b = action_fingerprint({"action": "write_file", "path": "b.go",
                                "content": "package b"})
        self.assertNotEqual(a, b)
        t = NoProgressTracker(2)
        self.assertFalse(t.record(a))
        self.assertFalse(t.record(b))

    def test_action_dataclass_supported(self):
        """agent.py passes Action(kind=..., payload=...) instances."""
        class Act:
            kind = "read_file"
            payload = {"path": "x.go"}
        a = action_fingerprint(Act())
        b = action_fingerprint({"action": "read_file", "path": "x.go"})
        self.assertEqual(a, b)


class TestQualityGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()
        git("init -b main", self.ws)
        git("config user.email t@t", self.ws)
        git("config user.name t", self.ws)
        (self.ws / "main.py").write_text("print('hi')\n")
        git("add -A", self.ws)
        git('commit -m init', self.ws)

    def tearDown(self):
        self._tmp.cleanup()

    def test_clean(self):
        (self.ws / "mod.py").write_text("def f():\n    return 1\n")
        report = antislop.quality_gate(self.ws, ["mod.py"],
                                       task={"id": "T", "requirement_id": "R",
                                             "expected_outcome": "x"})
        self.assertTrue(report.passed, [f.as_dict() for f in report.findings])

    def test_junk_file_detected(self):
        (self.ws / "notes.py.bak").write_text("old")
        report = antislop.quality_gate(self.ws, ["notes.py.bak"], task=None)
        self.assertTrue(any(f.check == "junk_file" for f in report.findings))

    def test_secret_detected(self):
        (self.ws / "cfg.py").write_text(
            'API_KEY = "sk-strata-ABCDEFGHIJKLMNOPQRSTUVWX"\n')
        report = antislop.quality_gate(self.ws, ["cfg.py"], task=None)
        self.assertTrue(any(f.check == "hardcoded_secret" for f in report.findings))
        self.assertFalse(report.passed)

    def test_todo_detected(self):
        (self.ws / "impl.py").write_text("def f():\n    # TODO: implement later\n    pass\n")
        report = antislop.quality_gate(self.ws, ["impl.py"], task=None)
        self.assertTrue(any(f.check == "todo_placeholder" for f in report.findings))

    def test_skipped_test_detected(self):
        (self.ws / "test_x.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            "    @unittest.skip('wip')\n    def test_a(self): pass\n")
        report = antislop.quality_gate(self.ws, ["test_x.py"], task=None)
        self.assertTrue(any(f.check == "skipped_test" for f in report.findings))

    def test_traceability_info(self):
        (self.ws / "m.py").write_text("x = 1\n")
        report = antislop.quality_gate(self.ws, ["m.py"],
                                       task={"id": "T", "requirement_id": None,
                                             "expected_outcome": "x"})
        self.assertTrue(any(f.check == "traceability" and f.severity == "info"
                            for f in report.findings))

    def test_undeclared_python_dep(self):
        (self.ws / "app.py").write_text("import requests\n")
        report = antislop.quality_gate(self.ws, ["app.py"], task=None)
        self.assertTrue(any(f.check == "undeclared_dependency"
                            for f in report.findings))


class TestVerificationEngine(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        env = make_env(Path(self._tmp.name) / "ws", git_init=True)
        self.env = env
        self.store: Store = env["store"]
        project = self.store.create_project("p", "obj", str(env["workspace"]))
        self.project = project
        task = self.store.add_task(project["id"], "t", "developer",
                                   expected_outcome="x")
        self.task = task
        self.events = []
        self.engine = ExecutionEngine(
            env["workspace"],
            recorder=lambda k, t, p: (self.events.append((k, t, p)),
                                      self.store.add_event(self.project["id"], t, k, p)))
        self.vengine = VerificationEngine(self.store, self.engine)

    def tearDown(self):
        self.env["store"].close()
        self._tmp.cleanup()

    def _evidence_for_claim(self):
        self.store.add_evidence(self.project["id"], self.task["id"], "test_run",
                                True, "tests passed")
        self.store.add_evidence(self.project["id"], self.task["id"], "review",
                                True, "clean")
        self.engine.run("echo work", task_id=self.task["id"])
        self.engine.write_file("f.txt", "x", task_id=self.task["id"])

    def test_false_completion_rejected(self):
        """Scenario 11: claim with no executed operations and no evidence."""
        result = self.vengine.verify_task(self.project, self.task)
        self.assertFalse(result.passed)
        names = {c["name"]: c["passed"] for c in result.checks}
        self.assertFalse(names["test_evidence"])
        self.assertFalse(names["executed_operations"])

    def test_evidence_backed_completion_passes(self):
        self._evidence_for_claim()
        result = self.vengine.verify_task(self.project, self.task)
        self.assertTrue(result.passed, result.summary())

    def test_failing_test_evidence_blocks(self):
        self.store.add_evidence(self.project["id"], self.task["id"], "test_run",
                                False, "tests failed")
        self.store.add_evidence(self.project["id"], self.task["id"], "review",
                                True, "clean")
        self.engine.run("echo work", task_id=self.task["id"])
        result = self.vengine.verify_task(self.project, self.task)
        self.assertFalse(result.passed)

    def test_verify_command_runs(self):
        self._evidence_for_claim()
        task = dict(self.task)
        task["verify_command"] = "git status --porcelain"
        result = self.vengine.verify_task(self.project, task)
        self.assertTrue(result.passed)
        self.assertTrue(any(c["name"] == "verify_command" and c["passed"]
                            for c in result.checks))

    def test_verification_evidence_persisted(self):
        self._evidence_for_claim()
        self.vengine.verify_task(self.project, self.task)
        ev = self.store.task_evidence(self.task["id"], kind="verification")
        self.assertEqual(len(ev), 1)
        self.assertTrue(ev[0]["passed"])

    def test_diff_sanity_fails_when_no_diff_vs_base_commit(self):
        self.engine.write_file("init.txt", "hello\n", task_id=self.task["id"])
        base = self.engine.commit_all("initial commit", task_id=self.task["id"])
        self.assertIsNotNone(base)
        self.store.add_evidence(self.project["id"], self.task["id"], "test_run",
                                True, "tests passed")
        self.store.add_evidence(self.project["id"], self.task["id"], "review",
                                True, "clean")
        self.engine.run("echo inspect", task_id=self.task["id"])
        result = self.vengine.verify_task(self.project, self.task,
                                          base_commit=base)
        names = {c["name"]: c["passed"] for c in result.checks}
        self.assertFalse(names["diff_sanity"])
        self.assertFalse(result.passed)

    def test_no_progress_allows_alternating_runs_and_catches_read_streak(self):
        tracker = NoProgressTracker(2)
        a = action_fingerprint({"action": "run", "command": "go build ./..."})
        b = action_fingerprint({"action": "run", "command": "go test ./..."})
        self.assertNotEqual(a, b)
        self.assertFalse(tracker.record(a))
        self.assertFalse(tracker.record(b))
        self.assertFalse(tracker.record(a))
        read_tracker = NoProgressTracker(2)
        stalled = False
        for i in range(5):
            r = action_fingerprint({"action": "read_file", "path": f"f{i}.go"})
            stalled = read_tracker.record(r, diff_hash="d0", test_state="t0")
        self.assertTrue(stalled)


if __name__ == "__main__":
    unittest.main()
