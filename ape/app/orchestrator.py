"""APE Orchestrator (mission §3.2, §7): the authority.

Owns the lifecycle: state, scheduling, lock, budgets, retries, checkpoints,
recovery, completion pipeline, and the BLOCKED decision.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from ape.app.agent import AgentRuntime
from ape.app.control import ControlPlane
from ape.app.intake import detect_test_command, detect_toolchain
from ape.app.antislop import quality_gate
from ape.app.verify import VerificationEngine
from ape.domain.antirecursion import RetryBudget
from ape.domain.fsm import TaskState
from ape.domain.policy import Policy
from ape.domain.ports import (AgentLock, ExecutionBackend,
                               InferenceGateway, ProjectStore)


class Orchestrator:
    def __init__(self, store: ProjectStore, policy: Policy,
                 strata: InferenceGateway, data_dir: Path | str,
                 control: ControlPlane | None = None, *,
                 make_engine: Callable[..., ExecutionBackend] | None = None,
                 make_lock: Callable[..., AgentLock] | None = None):
        self.store = store
        self.policy = policy
        self.strata = strata
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.data_dir / "agent.lock"
        self.control = control if control is not None else ControlPlane(store)
        self._make_engine = make_engine
        self._make_lock = make_lock

    # ------------------------------------------------------------- helpers
    def _lock(self, limits: dict) -> AgentLock:
        if self._make_lock is None:
            raise RuntimeError("orchestrator: no lock factory injected")
        return self._make_lock(self.lock_path, int(limits["lock_stale_s"]))

    def engine_for(self, project: dict) -> ExecutionBackend:
        pid = project["id"]

        def recorder(kind: str, task_id: str | None, payload: dict) -> None:
            self.store.add_event(pid, task_id, kind, payload)

        if self._make_engine is None:
            raise RuntimeError("orchestrator: no engine factory injected")
        return self._make_engine(project["workspace"], recorder=recorder)

    def project_test_command(self, project: dict, task: dict | None) -> str | None:
        if task and task.get("test_command"):
            return task["test_command"]
        ws = Path(project["workspace"])
        return detect_test_command(ws, detect_toolchain(ws))

    # ------------------------------------------------------------ recovery
    def recover(self, project: dict) -> list[str]:
        """Startup recovery: reclaim stale locks, resume interrupted tasks."""
        pid = project["id"]
        notes: list[str] = []
        limits = self.policy.limits(pid)
        lock = self._lock(limits)
        info = lock.read()
        if info:
            if lock.is_stale(info):
                self.store.add_event(pid, None, "lock_reclaimed",
                                      {"stale_lock": info})
                lock.release()
                notes.append("reclaimed stale agent lock")
        for task in self.store.list_tasks(pid):
            status = task["status"]
            if status in ("RUNNING", "TESTING", "REVIEWING", "VERIFYING"):
                # interrupted mid-execution: resume via RECOVERING
                self.store.transition(task["id"], TaskState.RECOVERING,
                                      "restart recovery: was " + status)
                self.store.transition(task["id"], TaskState.RUNNING,
                                      "resumed from checkpoint")
                self.store.add_event(pid, task["id"], "recovered",
                                      {"was": status})
                notes.append(f"recovered task {task['id']} (was {status})")
            elif status == "RECOVERING":
                self.store.transition(task["id"], TaskState.RUNNING,
                                      "resumed from checkpoint")
                notes.append(f"resumed task {task['id']} from RECOVERING")
        return notes

    # --------------------------------------------------------- control hooks
    def _sample_control(self, project: dict) -> str:
        """Sample the desired control state between tasks (rfc-v2.1 §6).

        Returns the applied desired state ('' when nothing is pending).
        Pause checkpoints the current operation; stop cancels between tasks
        and leaves the in-flight task's state recoverable.
        """
        state = self.control.state(project["id"])
        desired = state["desired_state"]
        if desired not in ("paused", "stopped"):
            return ""
        pid = project["id"]
        active = [t for t in self.store.list_tasks(pid)
                  if t["status"] in (TaskState.RUNNING.value,
                                      TaskState.RECOVERING.value,
                                      TaskState.TESTING.value,
                                      TaskState.REVIEWING.value,
                                      TaskState.VERIFYING.value)]
        cur = active[0] if active else None
        if desired == "paused":
            engine = self.engine_for(project)
            commit = engine.head_commit() if cur else None
            if cur:
                self.store.add_checkpoint(pid, cur["id"], commit,
                                           "pause checkpoint")
            self.store.set_project_status(pid, "paused")
        else:
            self.store.set_project_status(pid, "stopped")
        self.store.add_event(pid, cur["id"] if cur else None, "control_applied",
                              {"desired": desired, "reason": state["reason"],
                               "generation": state["generation"]})
        self.control.idle(pid, f"applied {desired}")
        return desired

    # ---------------------------------------------------------- main loop
    def run(self, project_id: str, max_tasks: int | None = None) -> dict:
        project = self.store.resolve_project(project_id)
        pid = project["id"]
        limits = self.policy.limits(pid)
        lock = self._lock(limits)
        recovery_notes = self.recover(project)
        executed = 0
        control_applied = ""
        # resume interrupted work first (restart recovery)
        while True:
            active = [t for t in self.store.list_tasks(pid)
                      if t["status"] in (TaskState.RUNNING.value,
                                          TaskState.RECOVERING.value)]
            if not active:
                break
            applied = self._sample_control(project)
            if applied:
                control_applied = applied
                break
            lock.acquire(active[0]["id"], active[0]["role"])
            try:
                applied = self._run_task(project, active[0], limits, lock)
            finally:
                lock.release()
            executed += 1
            if applied:
                control_applied = applied
                break
        while not control_applied:
            self.store.refresh_ready(pid)
            task = self.store.next_ready(pid)
            if task is None:
                break
            if max_tasks is not None and executed >= max_tasks:
                break
            applied = self._sample_control(project)
            if applied:
                control_applied = applied
                break
            lock.acquire(task["id"], task["role"])
            try:
                applied = self._run_task(project, task, limits, lock)
            finally:
                lock.release()
            executed += 1
            if applied:
                control_applied = applied
                break
        # final project gate (skipped when control applied: paused/stopped)
        if control_applied:
            status = self.store.get_project(pid)["status"]
        else:
            status = self._final_gate(project)
        return {"tasks_executed": executed, "recovery": recovery_notes,
                "project_status": status, "control": control_applied}

    # ---------------------------------------------------------- task cycle
    def _run_task(self, project: dict, task: dict, limits: dict,
                  lock: AgentLock) -> str:
        pid, tid = project["id"], task["id"]
        engine = self.engine_for(project)
        agent = AgentRuntime(self.store, self.strata, engine, self.policy)
        retry_budget = RetryBudget(self.store, pid, tid,
                                   int(limits["max_retries_per_signature"]))
        base_commit = engine.head_commit()
        retry_note = ""
        attempt = 0
        max_attempts = int(limits["max_retries_per_signature"]) + 1

        def should_stop() -> str:
            desired = self.control.state(pid)["desired_state"]
            return desired if desired in ("paused", "stopped") else ""

        while attempt < max_attempts:
            task = self.store.get_task(tid)  # fresh
            if task["status"] == TaskState.READY.value:
                self.store.transition(tid, TaskState.RUNNING,
                                      f"orchestrator start (attempt {attempt + 1})")
            elif task["status"] == TaskState.RECOVERING.value:
                self.store.transition(tid, TaskState.RUNNING,
                                      f"retry attempt {attempt + 1}")
            self.store.set_project_status(pid, "active")
            start = time.monotonic()
            self.store.add_checkpoint(pid, tid, base_commit,
                                      f"task start checkpoint attempt {attempt + 1}")
            outcome = agent.run_task(project, task, limits,
                                     retry_note=retry_note,
                                     should_stop=should_stop)
            lock.heartbeat()
            self.store.add_event(pid, tid, "task_cycle_end", {
                "outcome": outcome.outcome, "detail": outcome.detail[:1000],
                "cycles": outcome.cycles, "attempt": attempt + 1,
                "duration_s": round(time.monotonic() - start, 1)})

            if outcome.outcome in ("paused", "stopped"):
                # Control plane requested pause/stop: leave task state
                # recoverable and apply control without marking FAILED/BLOCKED.
                return self._sample_control(project) or outcome.outcome
            if outcome.outcome == "complete":
                done = self._completion_pipeline(project, task, engine, base_commit)
                if done:
                    return ""
                # pipeline failed -> fall through to retry/blocked handling
            elif outcome.outcome == "blocked":
                self.store.transition(tid, TaskState.BLOCKED,
                                      f"agent blocked: {outcome.detail[:300]}")
                self.store.add_evidence(pid, tid, "verification", False,
                                        "agent blocked", {"detail": outcome.detail})
                return ""
            elif outcome.outcome == "context":
                self.store.transition(tid, TaskState.BLOCKED,
                                      f"context insufficient: {outcome.detail[:300]}")
                self.store.add_checkpoint(pid, tid, engine.head_commit(),
                                          "context exhaustion checkpoint")
                return ""
            elif outcome.outcome == "gateway":
                self.store.transition(tid, TaskState.FAILED,
                                      f"gateway failure: {outcome.detail[:300]}")
            elif outcome.outcome == "stalled":
                self.store.transition(tid, TaskState.FAILED,
                                      f"stalled: {outcome.detail[:300]}")
            elif outcome.outcome == "budget":
                self.store.transition(tid, TaskState.FAILED,
                                      f"budget: {outcome.detail[:300]}")
                self.store.add_checkpoint(pid, tid, engine.head_commit(),
                                          "budget exhaustion checkpoint")
                # budget exhaustion: safe stop; continue with other tasks
                return ""

            # failure path: retry budget with changed diagnosis.
            # authorize() compares the NEW diagnosis against the stored one
            # from the previous failure; record_failure() then stores it.
            signature = f"outcome:{outcome.outcome}"
            diagnosis = self._diagnose(pid, tid, outcome)
            allowed, why = retry_budget.authorize(signature, diagnosis)
            retry_budget.record_failure(signature, diagnosis)
            if allowed and attempt + 1 < max_attempts:
                self.store.transition(tid, TaskState.RECOVERING,
                                      f"retry authorized: {why}")
                self.store.add_event(pid, tid, "retry", {
                    "attempt": attempt + 2, "signature": signature,
                    "diagnosis": diagnosis, "justification": why})
                retry_note = (f"[RECOVERY attempt {attempt + 2}] Previous attempt ended: "
                              f"{outcome.outcome}. Diagnosis: {diagnosis}. "
                              f"Take a DIFFERENT corrective action.")
                attempt += 1
                continue
            # exhausted
            self.store.transition(tid, TaskState.BLOCKED,
                                  f"retry exhausted: {why}")
            self.store.add_event(pid, tid, "blocked", {"why": why,
                                                        "diagnosis": diagnosis})
            return ""
        return ""

    # --------------------------------------------------- completion pipeline
    def _completion_pipeline(self, project: dict, task: dict,
                              engine: ExecutionBackend,
                              base_commit: str | None) -> bool:
        """TESTING -> REVIEWING -> VERIFYING. Returns True when COMPLETED."""
        pid, tid = project["id"], task["id"]
        # --- TESTING
        self.store.transition(tid, TaskState.TESTING, "claim_complete: running tests")
        test_cmd = self.project_test_command(project, task)
        if test_cmd:
            result = engine.run(test_cmd, task_id=tid, timeout_s=900, internal=True)
            passed = result.ok
            summary = f"`{test_cmd}` exit={result.exit_code} in {result.duration_s}s"
        else:
            passed, result = True, None
            summary = "no test command declared — testing phase passed trivially"
        self.store.add_evidence(pid, tid, "test_run", passed, summary, {
            "command": test_cmd,
            "exit_code": result.exit_code if result else None,
            "stdout_tail": (result.stdout[-1500:] if result else ""),
            "stderr_tail": (result.stderr[-800:] if result else "")})
        self.store.add_event(pid, tid, "testing_done", {"passed": passed,
                                                         "summary": summary})
        if not passed:
            self.store.transition(tid, TaskState.FAILED, "tests failed at completion")
            return False

        # --- REVIEWING (anti-slop quality gate)
        self.store.transition(tid, TaskState.REVIEWING, "tests passed: quality gate")
        changed = self._changed_since(engine, base_commit)
        diff_stat = ""
        if base_commit:
            stat = engine.run(f"git diff --stat {base_commit}..HEAD", task_id=tid,
                               timeout_s=60, internal=True)
            diff_stat = stat.stdout[-2000:] if stat.ok else ""
        report = quality_gate(Path(project["workspace"]), changed, diff_stat, task)
        self.store.add_evidence(pid, tid, "review", report.passed,
                                f"{len(report.errors)} errors, {len(report.warnings)} warnings",
                                report.as_dict())
        self.store.add_event(pid, tid, "review_done", report.as_dict())
        if not report.passed:
            self.store.transition(tid, TaskState.FAILED,
                                   "quality gate errors: " +
                                   "; ".join(f.detail for f in report.errors[:3]))
            return False

        # --- VERIFYING
        self.store.transition(tid, TaskState.VERIFYING, "quality gate passed")
        verifier = VerificationEngine(self.store, engine)
        vresult = verifier.verify_task(project, self.store.get_task(tid),
                                       base_commit=base_commit)
        self.store.add_event(pid, tid, "verification_done",
                              {"passed": vresult.passed, "checks": vresult.checks})
        if vresult.passed:
            self.store.transition(tid, TaskState.COMPLETED,
                                   "verification evidence present and passing")
            commit = engine.commit_all(f"ape: complete task {tid}", task_id=tid,
                                        internal=True)
            self.store.add_checkpoint(pid, tid, commit, "completed")
            return True
        self.store.transition(tid, TaskState.FAILED, "verification failed")
        return False

    def _changed_since(self, engine: ExecutionBackend,
                        base_commit: str | None) -> list[str]:
        if base_commit:
            result = engine.run(f"git diff --name-only {base_commit}", timeout_s=60,
                                internal=True)
            files = [l.strip() for l in result.stdout.splitlines() if l.strip()]
        else:
            files = []
        untracked = engine.untracked_files()
        seen = set(files)
        return files + [f for f in untracked if f not in seen]

    # ------------------------------------------------------------- diagnose
    def _diagnose(self, pid: str, tid: str, outcome) -> str:
        events = self.store.recent_events(pid, tid, limit=60)
        last_error = ""
        for ev in reversed(events):
            if ev["kind"] in ("gateway_error", "parse_error", "no_progress",
                               "action_rejected", "testing_done"):
                payload = ev["payload"]
                last_error = str(payload.get("error") or payload.get("summary")
                                  or payload.get("reason") or "")[:300]
                if last_error:
                    break
        return (f"outcome={outcome.outcome}; detail={outcome.detail[:200]}; "
                 f"last_signal={last_error}")

    # ----------------------------------------------------------- final gate
    def _final_gate(self, project: dict) -> str:
        pid = project["id"]
        self.store.refresh_ready(pid)
        tasks = self.store.list_tasks(pid)
        mandatory = [t for t in tasks if t["mandatory"]]
        incomplete = [t for t in mandatory if t["status"] != TaskState.COMPLETED.value]
        if not incomplete:
            # project-level verification: run the test command once more
            engine = self.engine_for(project)
            test_cmd = self.project_test_command(project, None)
            passed = True
            detail = "no project test command"
            if test_cmd:
                result = engine.run(test_cmd, timeout_s=900)
                passed = result.ok
                detail = f"`{test_cmd}` exit={result.exit_code}"
            self.store.add_evidence(pid, "PROJECT", "verification", passed,
                                    f"project gate: {detail}", {"test": test_cmd})
            if passed:
                for r in self.store.list_requirements(pid):
                    if r["kind"] == "acceptance" and r["mandatory"]:
                        self.store.set_requirement_status(r["id"], "met")
                self.store.set_project_status(pid, "completed")
                return "completed"
            self.store.set_project_status(pid, "blocked")
            return "blocked (project tests failed)"
        blocked = [t for t in incomplete if t["status"] == TaskState.BLOCKED.value]
        # after refresh_ready, any remaining PENDING task has unsatisfied deps
        # (failed/blocked parents) -> not runnable
        runnable = [t for t in tasks if t["status"] in
                    (TaskState.READY.value, TaskState.RUNNING.value,
                     TaskState.RECOVERING.value)]
        if not runnable:
            # tasks remain but nothing is eligible to run (budget exhaustion,
            # failed tasks awaiting human intervention, or all blocked)
            self.store.set_project_status(pid, "blocked")
            return "blocked"
        if len(blocked) == len(incomplete):
            self.store.set_project_status(pid, "blocked")
            return "blocked"
        self.store.set_project_status(pid, "active")
        return "active (tasks remain)"
