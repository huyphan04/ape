"""Anti-Recursion Engine (mission §4): failure signatures, retry budget,
no-progress detection. Deterministic — no LLM in this path.
"""

from __future__ import annotations

import hashlib
import json


def failure_signature(role: str, action, result_summary: str = "") -> str:
    """Stable signature of a failed action: role + action kind + target.

    Accepts a raw action dict or an ape.agent.Action instance.
    """
    if isinstance(action, dict):
        kind = str(action.get("action", "?"))
        target = (action.get("command") or action.get("path")
                  or action.get("reason") or action.get("summary") or "")
    else:  # Action dataclass
        kind = str(getattr(action, "kind", "?"))
        payload = getattr(action, "payload", {}) or {}
        target = (payload.get("command") or payload.get("path")
                  or payload.get("reason") or payload.get("summary") or "")
    target = " ".join(str(target).split())[:200]
    raw = f"{role}|{kind}|{target}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def action_fingerprint(action) -> str:
    """Fingerprint of a proposed action (for repeat detection).

    Coarse by design: the action kind, plus a short payload digest only for
    kinds whose argument is the work product (write_file, decompose). The
    read-only kinds (read_file, run) collapse to their kind alone, so repeated
    reads or commands with no write or claim trip the no-progress detector.
    (Pilot defect T-456a765f20: 40+ cycles re-reading the same files under
    distinct paths never stalled because each path was a distinct fingerprint.)
    Accepts a raw action dict or an ape.agent.Action instance.
    """
    if isinstance(action, dict):
        kind = str(action.get("action", "?"))
        payload = action
    else:  # Action dataclass
        kind = str(getattr(action, "kind", "?"))
        payload = getattr(action, "payload", {}) or {}
    if kind in ("read_file", "run", "claim_complete", "block", "noop"):
        return kind
    target = (payload.get("path") or payload.get("command")
              or payload.get("reason") or payload.get("summary")
              or json.dumps(payload, sort_keys=True, default=str)[:200])
    return f"{kind}|{hashlib.sha1(str(target).encode('utf-8')).hexdigest()[:10]}"


class RetryBudget:
    """Max N retries per failure signature; a retry must change the diagnosis.

    The Orchestrator calls `authorize` before re-running a failed task cycle.
    `changed_diagnosis` is provided by the caller (the corrective action text
    recorded with the retry); identical signature + no change = rejected.
    """

    def __init__(self, store, project_id: str, task_id: str, max_retries: int):
        self.store = store
        self.pid = project_id
        self.tid = task_id
        self.max_retries = max_retries

    def record_failure(self, signature: str, detail: str) -> int:
        return self.store.bump_error(self.pid, self.tid, signature, detail)

    def authorize(self, signature: str, diagnosis: str) -> tuple[bool, str]:
        count = self.store.error_count(self.pid, self.tid, signature)
        if count == 0:
            return True, "first attempt"
        retries_used = count - 1  # first failure is not a retry
        if retries_used >= self.max_retries:
            return False, (f"retry budget exhausted for signature {signature} "
                           f"({retries_used}/{self.max_retries})")
        last = self.store.conn.execute(
            "SELECT detail FROM error_signatures WHERE project_id=? AND task_id=?"
            " AND signature=?", (self.pid, self.tid, signature)).fetchone()
        last_detail = (last["detail"] if last else "") or ""
        # A retry is justified only when the diagnosis changed.
        if diagnosis.strip() and diagnosis.strip() != last_detail.strip():
            return True, f"justified retry {retries_used + 1}/{self.max_retries}"
        return False, (f"unjustified retry: signature {signature} repeated with "
                       f"unchanged diagnosis")


class NoProgressTracker:
    """Two consecutive cycles with no measurable change = stalled.

    The fingerprint covers task state, git diff hash, test results, error
    signatures, completed subtasks, and the last action fingerprint.
    """

    def __init__(self, threshold: int):
        self.threshold = threshold
        self.history: list[str] = []

    def record(self, fingerprint: str) -> bool:
        """Returns True when the cycle count at this fingerprint reaches the
        threshold (i.e. the fingerprint repeated `threshold` times in a row)."""
        self.history.append(fingerprint)
        if len(self.history) >= self.threshold:
            tail = self.history[-self.threshold:]
            if len(set(tail)) == 1:
                return True
        return False

    @staticmethod
    def compute(store, project: dict, task: dict, diff_hash: str,
                test_state: str, action_fp: str) -> str:
        subtasks = store.conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_id=?", (task["id"],)).fetchone()[0]
        completed = store.conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE parent_id=? AND status='COMPLETED'",
            (task["id"],)).fetchone()[0]
        errors = store.conn.execute(
            "SELECT COALESCE(SUM(count),0) FROM error_signatures WHERE project_id=?"
            " AND task_id=?", (project["id"], task["id"])).fetchone()[0]
        payload = {
            "state": task["status"],
            "diff": diff_hash,
            "tests": test_state,
            "subtasks": f"{completed}/{subtasks}",
            "errors": errors,
            "action": action_fp,
        }
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]