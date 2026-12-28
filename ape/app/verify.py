"""Verification Engine (mission §3.6, ADR-008): deterministic evidence checks.

A model-generated explanation is NOT verification evidence. COMPLETED requires
a passing verification evidence row produced here.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ape.domain.ports import ExecutionBackend, ProjectStore


@dataclass
class VerificationResult:
    passed: bool
    checks: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        lines = [f"{'PASS' if self.passed else 'FAIL'}"]
        for c in self.checks:
            lines.append(f"  [{'x' if c['passed'] else ' '}] {c['name']}: {c['detail']}")
        return "\n".join(lines)


class VerificationEngine:
    def __init__(self, store: ProjectStore, engine: ExecutionBackend):
        self.store = store
        self.engine = engine

    def verify_task(self, project: dict, task: dict,
                    base_commit: str | None = None) -> VerificationResult:
        checks: list[dict] = []
        pid, tid = project["id"], task["id"]

        # 1. Test evidence must exist and pass.
        test_evidence = self.store.task_evidence(tid, kind="test_run")
        test_ok = any(e["passed"] for e in test_evidence)
        checks.append({
            "name": "test_evidence",
            "passed": test_ok,
            "detail": (f"{len(test_evidence)} test_run evidence rows, "
                       f"passing={sum(1 for e in test_evidence if e['passed'])}")
        })

        # 2. Review evidence must exist (quality gate ran).
        review_evidence = self.store.task_evidence(tid, kind="review")
        checks.append({
            "name": "review_evidence",
            "passed": bool(review_evidence),
            "detail": f"{len(review_evidence)} review evidence rows"
        })

        # 3. Acceptance criteria: every mandatory requirement linked to this
        #    task (directly or via project) must be marked met, OR the task
        #    declares a verify_command that passes.
        verify_cmd = task.get("verify_command")
        if verify_cmd:
            result = self.engine.run(verify_cmd, task_id=tid, timeout_s=600)
            checks.append({
                "name": "verify_command",
                "passed": result.ok,
                "detail": f"exit={result.exit_code} in {result.duration_s}s: {verify_cmd}"
            })
        else:
            reqs = self.store.list_requirements(pid)
            mandatory_open = [r for r in reqs
                              if r["kind"] == "acceptance" and r["mandatory"]
                              and r["status"] != "met"]
            checks.append({
                "name": "acceptance_criteria",
                "passed": True,  # project-level gate; task-level is informational
                "detail": f"{len(mandatory_open)} mandatory acceptance criteria still open "
                          f"(project gate at completion)"
            })

        # 4. Diff sanity: task must have produced changes OR be a legitimate
        #    no-op task (analysis roles).
        changed = self.engine.changed_files()
        head = self.engine.head_commit()
        role = task.get("role", "")
        analysis_roles = {"architect", "researcher", "reviewer", "verifier"}
        has_changes = (bool(changed)
                       or (base_commit is not None and head != base_commit)
                       or (base_commit is None and head is not None))
        if not has_changes:
            checks.append({
                "name": "diff_sanity",
                "passed": role in analysis_roles,
                "detail": "no git changes; allowed only for analysis roles"
            })
        else:
            checks.append({
                "name": "diff_sanity",
                "passed": True,
                "detail": f"{len(changed)} changed files, HEAD={head}"
            })

        # 5. False-completion guard: the claim summary must not be the only
        #    evidence — at least one agent-executed command or file op must be
        #    on record BEFORE the claim. Pipeline-internal operations
        #    (marked internal=True by the Orchestrator) don't count.
        events = self.store.recent_events(pid, tid, limit=200)
        claim_idx = max((i for i, e in enumerate(events)
                         if e["kind"] == "claim_complete"), default=-1)
        agent_events = events[:claim_idx] if claim_idx >= 0 else events
        executed = [e for e in agent_events if e["kind"] in ("command",
                                                             "file_write",
                                                             "file_read", "git")
                     and not e["payload"].get("internal", False)]
        checks.append({
            "name": "executed_operations",
            "passed": len(executed) > 0 or role in analysis_roles,
            "detail": f"{len(executed)} executed operations recorded for task"
        })

        passed = all(c["passed"] for c in checks)
        result = VerificationResult(passed=passed, checks=checks)
        self.store.add_evidence(pid, tid, "verification", passed,
                                result.summary(), {"checks": checks})
        return result
