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

    Includes a short digest of the command/path for `run` and `read_file` so
    distinct commands (e.g. `go build` -> `go test`) do not collide. Repeated
    read-only loops across distinct paths are bounded separately by
    NoProgressTracker's read-only streak limit.
    Accepts a raw action dict or an ape.agent.Action instance.
    """
    if isinstance(action, dict):
        kind = str(action.get("action", "?"))
        payload = action
    else:  # Action dataclass
        kind = str(getattr(action, "kind", "?"))
        payload = getattr(action, "payload", {}) or {}
    if kind in ("claim_complete", "block", "noop"):
        return kind
    if kind == "run":
        cmd = " ".join(str(payload.get("command") or "").split())
        return f"run|{hashlib.sha1(cmd.encode('utf-8')).hexdigest()[:10]}"
    if kind == "read_file":
        path = str(payload.get("path") or "")
        span = f"{payload.get('start_line', '')}:{payload.get('end_line', '')}"
        target = (f"{path}|{span}"
                  if (payload.get("start_line") is not None
                      or payload.get("end_line") is not None)
                  else path)
        return f"read_file|{hashlib.sha1(target.encode('utf-8')).hexdigest()[:10]}"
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
    """Consecutive cycles with no measurable change = stalled.

    The fingerprint covers task state, git diff hash, test results, error
    signatures, completed subtasks, and the last action fingerprint.
    In addition, `read_only_streak` counts consecutive cycles where neither
    `diff_hash` nor `test_state` changed; reaching `max(4, 2 * threshold)`
    also reports stalled (bounding read-only loops across distinct paths).
    """

    def __init__(self, threshold: int):
        self.threshold = threshold
        self.history: list[str] = []
        self.read_only_streak: int = 0
        self._last_progress_state: tuple[str, str] | None = None

    def record(self, fingerprint: str, *, diff_hash: str | None = None,
               test_state: str | None = None) -> bool:
        """Returns True when the cycle count at this fingerprint reaches the
        threshold (i.e. the fingerprint repeated `threshold` times in a row)
        or when consecutive cycles without diff_hash/test_state changes reach
        `max(4, 2 * threshold)`."""
        self.history.append(fingerprint)
        if diff_hash is not None or test_state is not None:
            cur = (diff_hash or "", test_state or "")
            if self._last_progress_state is not None and cur == self._last_progress_state:
                self.read_only_streak += 1
            else:
                self._last_progress_state = cur
                self.read_only_streak = 0
            if self.threshold and self.read_only_streak >= max(4, 2 * self.threshold):
                return True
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