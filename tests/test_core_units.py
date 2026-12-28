"""Unit tests: DAG validation, state machine, lock, execution engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from helpers import git, make_env

from ape.domain import dag
from ape.infra.execeng import ExecutionEngine, WorkspaceEscape
from ape.domain.fsm import TaskState, is_legal, legal_targets
from ape.infra.lockfile import LockFile, LockHeldError
from ape.infra.store import Store


class TestDag(unittest.TestCase):
    def setUp(self):
        self.tasks = [
            {"id": "A", "expected_outcome": "a", "depth": 0},
            {"id": "B", "expected_outcome": "b", "depth": 0},
            {"id": "C", "expected_outcome": "c", "depth": 1},
        ]

    def test_valid_dag(self):
        deps = {"C": ["A", "B"]}
        self.assertEqual(dag.validate_dag(self.tasks, deps, 3, 100), [])
        self.assertEqual(dag.topo_order(self.tasks, deps), ["A", "B", "C"])

    def test_cycle_rejected(self):
        deps = {"A": ["B"], "B": ["A"]}
        errors = dag.validate_dag(self.tasks, deps, 3, 100)
        self.assertTrue(any("cycle" in e for e in errors), errors)
        self.assertIsNotNone(dag.find_cycle(self.tasks, deps))

    def test_self_dependency(self):
        deps = {"A": ["A"]}
        errors = dag.validate_dag(self.tasks, deps, 3, 100)
        self.assertTrue(any("itself" in e for e in errors), errors)

    def test_depth_limit(self):
        tasks = [{"id": "X", "expected_outcome": "x", "depth": 4}]
        errors = dag.validate_dag(tasks, {}, 3, 100)
        self.assertTrue(any("depth" in e for e in errors), errors)

    def test_task_cap(self):
        tasks = [{"id": str(i), "expected_outcome": "x", "depth": 0}
                 for i in range(11)]
        errors = dag.validate_dag(tasks, {}, 3, 10)
        self.assertTrue(any("max_tasks" in e for e in errors), errors)

    def test_missing_expected_outcome(self):
        tasks = [{"id": "A", "expected_outcome": "", "depth": 0}]
        errors = dag.validate_dag(tasks, {}, 3, 100)
        self.assertTrue(any("expected_outcome" in e for e in errors), errors)

    def test_longer_cycle(self):
        deps = {"A": ["C"], "B": ["A"], "C": ["B"]}
        cycle = dag.find_cycle(self.tasks, deps)
        self.assertIsNotNone(cycle)


class TestFsm(unittest.TestCase):
    def test_legal_paths(self):
        self.assertTrue(is_legal("PENDING", "READY"))
        self.assertTrue(is_legal("READY", "RUNNING"))
        self.assertTrue(is_legal("RUNNING", "TESTING"))
        self.assertTrue(is_legal("TESTING", "REVIEWING"))
        self.assertTrue(is_legal("REVIEWING", "VERIFYING"))
        self.assertTrue(is_legal("VERIFYING", "COMPLETED"))
        self.assertTrue(is_legal("FAILED", "RECOVERING"))
        self.assertTrue(is_legal("RECOVERING", "RUNNING"))
        self.assertTrue(is_legal("BLOCKED", "READY"))

    def test_illegal_paths(self):
        self.assertFalse(is_legal("PENDING", "COMPLETED"))
        self.assertFalse(is_legal("RUNNING", "COMPLETED"))  # must go via pipeline
        self.assertFalse(is_legal("FAILED", "COMPLETED"))  # no silent completion
        self.assertFalse(is_legal("COMPLETED", "RUNNING"))
        self.assertFalse(is_legal("PENDING", "VERIFYING"))

    def test_completed_terminal(self):
        self.assertEqual(legal_targets("COMPLETED"), set())
        self.assertEqual(legal_targets("CANCELLED"), set())


class TestLock(unittest.TestCase):
    def test_acquire_and_held(self):
        with tempfile.TemporaryDirectory() as td:
            lock = LockFile(Path(td) / "agent.lock", stale_s=300)
            info = lock.acquire("T1", "developer")
            self.assertEqual(info["task_id"], "T1")
            with self.assertRaises(LockHeldError):
                lock.acquire("T2", "developer")  # same pid but held
            lock.release()
            info2 = lock.acquire("T2", "tester")
            self.assertEqual(info2["task_id"], "T2")

    def test_stale_reclaim(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "agent.lock"
            import json, time
            path.write_text(json.dumps({
                "pid": 999999, "host": "other", "task_id": "T1",
                "acquired_at": time.time() - 10000,
                "heartbeat_at": time.time() - 10000}))
            lock = LockFile(path, stale_s=300)
            self.assertTrue(lock.is_stale(lock.read()))
            info = lock.acquire("T2", "developer")  # reclaims
            self.assertEqual(info["task_id"], "T2")

    def test_heartbeat(self):
        with tempfile.TemporaryDirectory() as td:
            lock = LockFile(Path(td) / "agent.lock", stale_s=300)
            lock.acquire("T1", "developer")
            lock.heartbeat()
            info = lock.read()
            self.assertEqual(info["pid"], __import__("os").getpid())


class TestExecutionEngine(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()
        git("init -b main", self.ws)
        git("config user.email t@t", self.ws)
        git("config user.name t", self.ws)
        (self.ws / "a.txt").write_text("hello")
        git("add -A", self.ws)
        git('commit -m "init"', self.ws)
        self.events = []
        self.engine = ExecutionEngine(
            self.ws, recorder=lambda k, t, p: self.events.append((k, t, p)))

    def tearDown(self):
        self._tmp.cleanup()

    def test_run_command(self):
        r = self.engine.run("git status --porcelain", task_id="T1")
        self.assertTrue(r.ok)
        self.assertEqual(r.exit_code, 0)
        self.assertTrue(any(k == "command" for k, _, _ in self.events))

    def test_jail(self):
        self.engine.write_file("sub/b.txt", "x", task_id="T1")
        self.assertTrue((self.ws / "sub" / "b.txt").exists())
        with self.assertRaises(WorkspaceEscape):
            self.engine.resolve("../escape.txt")
        with self.assertRaises(WorkspaceEscape):
            self.engine.resolve(str(Path(self._tmp.name) / "outside.txt"))

    def test_read_write(self):
        self.engine.write_file("f.txt", "content!")
        self.assertEqual(self.engine.read_file("f.txt"), "content!")

    def test_diff_hash_and_changed(self):
        before = self.engine.diff_hash()
        self.engine.write_file("f.txt", "new")
        after = self.engine.diff_hash()
        self.assertNotEqual(before, after)
        self.assertIn("f.txt", self.engine.changed_files())

    def test_commit(self):
        self.engine.write_file("f.txt", "new")
        commit = self.engine.commit_all("test commit", task_id="T1")
        self.assertIsNotNone(commit)
        self.assertEqual(self.engine.head_commit(), commit)

    def test_destructive_flagged(self):
        r = self.engine.run("echo hi", task_id="T1")
        self.assertFalse(r.destructive)
        r2 = self.engine.run("git reset --hard HEAD", task_id="T1")
        self.assertTrue(r2.destructive)

    def test_timeout(self):
        r = self.engine.run("ping -n 6 127.0.0.1 >nul", task_id="T1", timeout_s=1)
        self.assertTrue(r.timed_out)
        self.assertFalse(r.ok)

    def test_edit_file_ok(self):
        self.engine.write_file("e.txt", "alpha\nbeta\ngamma\n", task_id="T1")
        op = self.engine.edit_file("e.txt", "beta", "BETA", task_id="T1")
        self.assertEqual(op.kind, "edit")
        self.assertEqual(self.engine.read_file("e.txt"), "alpha\nBETA\ngamma\n")

    def test_edit_file_missing_old_text(self):
        self.engine.write_file("e.txt", "alpha\nbeta\n", task_id="T1")
        with self.assertRaises(ValueError):
            self.engine.edit_file("e.txt", "nonexistent", "x", task_id="T1")

    def test_edit_file_ambiguous_old_text(self):
        self.engine.write_file("e.txt", "dup\ndup\n", task_id="T1")
        with self.assertRaises(ValueError):
            self.engine.edit_file("e.txt", "dup", "unique", task_id="T1")

    def test_edit_file_jail_escape(self):
        with self.assertRaises(WorkspaceEscape):
            self.engine.edit_file("../escape.txt", "a", "b", task_id="T1")

    def test_read_file_line_range(self):
        self.engine.write_file("lines.txt", "one\ntwo\nthree\nfour\nfive\n")
        snippet = self.engine.read_file("lines.txt", start_line=2, end_line=4)
        self.assertEqual(snippet, "2: two\n3: three\n4: four")

    def test_commit_all_special_chars(self):
        self.engine.write_file("sp.txt", "special\n")
        msg = 'feat: handle "quotes" & $special `chars` (ok!)'
        commit = self.engine.commit_all(msg, task_id="T1")
        self.assertIsNotNone(commit)
        log = self.engine.run("git log -1 --pretty=%s")
        self.assertEqual(log.stdout.strip(), msg)


class TestStoreDepsIsolation(unittest.TestCase):
    def test_all_deps_isolated_by_project(self):
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td) / "ape.db")
            try:
                p1 = store.create_project("p1", "obj1", td)
                p2 = store.create_project("p2", "obj2", td)
                t1a = store.add_task(p1["id"], "p1a", "developer", expected_outcome="a")
                t1b = store.add_task(p1["id"], "p1b", "developer", expected_outcome="b")
                t2a = store.add_task(p2["id"], "p2a", "developer", expected_outcome="a")
                t2b = store.add_task(p2["id"], "p2b", "developer", expected_outcome="b")
                store.add_dep(t1b["id"], t1a["id"])
                store.add_dep(t2b["id"], t2a["id"])
                d1 = store.all_deps(p1["id"])
                d2 = store.all_deps(p2["id"])
                self.assertEqual(d1, {t1b["id"]: [t1a["id"]]})
                self.assertEqual(d2, {t2b["id"]: [t2a["id"]]})
            finally:
                store.close()


class TestActionProtocol(unittest.TestCase):
    """parse_action robustness — discovered by the real pilot run: models emit
    raw newlines inside JSON string values and trailing prose."""

    def test_fenced(self):
        from ape.app.agent import parse_action
        a = parse_action('prefix\n```json\n{"action": "run", "command": "ls"}\n```')
        self.assertEqual(a.kind, "run")

    def test_bare(self):
        from ape.app.agent import parse_action
        a = parse_action('{"action": "noop"}')
        self.assertEqual(a.kind, "noop")

    def test_trailing_prose(self):
        from ape.app.agent import parse_action
        a = parse_action('{"action": "run", "command": "ls"}\n\nThat runs ls.')
        self.assertEqual(a.kind, "run")

    def test_raw_newlines_repaired(self):
        from ape.app.agent import parse_action
        reply = ('{"action": "write_file", "path": "a.go", "content": '
                 '"line1\nline2\nline3"}')
        a = parse_action(reply)
        self.assertEqual(a.kind, "write_file")
        self.assertIn("line1\nline2", a.payload["content"])

    def test_raw_tabs_repaired(self):
        from ape.app.agent import parse_action
        a = parse_action('{"action": "run", "command": "echo\tx"}')
        self.assertEqual(a.payload["command"], "echo\tx")

    def test_brace_in_string(self):
        from ape.app.agent import parse_action
        a = parse_action('{"action": "run", "command": "echo {hi}"} trailing')
        self.assertEqual(a.payload["command"], "echo {hi}")

    def test_unknown_action_kept(self):
        from ape.app.agent import parse_action
        a = parse_action('{"action": "spawn_agent", "name": "x"}')
        self.assertEqual(a.kind, "spawn_agent")  # gate rejects, parser keeps

    def test_no_json(self):
        from ape.app.agent import ActionParseError, parse_action
        with self.assertRaises(ActionParseError):
            parse_action("<tool_call>\n<function=read_file>\n</tool_call>")


class TestToolCallNormalization(unittest.TestCase):
    """Strata native tool-call markup normalized at the protocol boundary
    (pilot defect: the model kept emitting <tool_call>from training)."""

    def test_read_file_tool_call(self):
        from ape.app.agent import parse_action
        reply = ("<tool_call>\n<function=read_file>\n"
                 "<parameter=path>\ninternal/task/task.go\n</parameter>\n"
                 "</function>\n</tool_call>")
        a = parse_action(reply)
        self.assertEqual(a.kind, "read_file")
        self.assertEqual(a.payload["path"], "internal/task/task.go")

    def test_run_tool_call(self):
        from ape.app.agent import parse_action
        reply = ("<tool_call>\n<function=run>\n<parameter=command>\n"
                 "go build ./...\n</parameter>\n</function>\n</tool_call>")
        a = parse_action(reply)
        self.assertEqual(a.kind, "run")
        self.assertEqual(a.payload["command"], "go build ./...")

    def test_nested_action_run_command(self):
        from ape.app.agent import parse_action
        reply = ("<tool_call>\n<function=action>\n<parameter=run>\n"
                 "<parameter=command>\ntype internal\\task\\task.go\n"
                 "</parameter>\n</parameter>\n</function>\n</tool_call>")
        a = parse_action(reply)
        self.assertEqual(a.kind, "run")
        self.assertIn("type", a.payload["command"])

    def test_write_file_tool_call(self):
        from ape.app.agent import parse_action
        reply = ("<tool_call>\n<function=write_file>\n<parameter=path>\n"
                 "main.go\n</parameter>\n<parameter=content>\npackage main\n"
                 "</parameter>\n</function>\n</tool_call>")
        a = parse_action(reply)
        self.assertEqual(a.kind, "write_file")
        self.assertEqual(a.payload["path"], "main.go")
        self.assertIn("package main", a.payload["content"])

    def test_claim_complete_tool_call(self):
        from ape.app.agent import parse_action
        reply = ("<tool_call>\n<function=claim_complete>\n<parameter=summary>\n"
                 "all done\n</parameter>\n</function>\n</tool_call>")
        a = parse_action(reply)
        self.assertEqual(a.kind, "claim_complete")
        self.assertEqual(a.payload["summary"], "all done")

    def test_unknown_tool_call_rejected_by_vocabulary(self):
        from ape.app.agent import parse_action
        reply = ("<tool_call>\n<function=spawn_agent>\n<parameter=name>\n"
                 "x\n</parameter>\n</function>\n</tool_call>")
        a = parse_action(reply)
        self.assertEqual(a.kind, "spawn_agent")  # gate rejects, parser keeps


if __name__ == "__main__":
    unittest.main()
