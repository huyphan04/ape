"""Sequential Agent Runtime (mission §3.3, ADR-005).

ONE runtime, six roles. The Orchestrator calls `run_task`; the runtime loads
role instructions, requests inference through the Strata adapter, parses the
JSON action, passes it through the policy gate, executes it via the Execution
Engine, and evaluates progress. No role spawns anything.
"""

from __future__ import annotations

import json
import re
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Callable

from ape.domain import dag
from ape.domain.antirecursion import (NoProgressTracker, action_fingerprint,
                               failure_signature)
from ape.domain.ports import (ExecutionBackend, GatewayError,
                               InferenceGateway, ProjectStore,
                               WorkspaceEscape)
from ape.domain.roles import build_user_context, system_prompt

KNOWN_ACTIONS = {"run", "read_file", "edit_file", "write_file", "decompose",
                "claim_complete", "block", "noop"}

FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*<function=(\w+)>(.*?)</function>\s*</tool_call>", re.S)
PARAM_RE = re.compile(r"<parameter=(\w+)>(.*?)(?:</parameter>|$)", re.S)


def _extract_params(text: str) -> dict:
    """Extract <parameter=name>value</parameter> pairs, flattening nesting."""
    params: dict = {}
    for m in PARAM_RE.finditer(text):
        name, val = m.group(1), m.group(2).strip()
        if "<parameter=" in val:
            params.update(_extract_params(val))
        else:
            params[name] = val
    return params


def _tool_call_to_action(func: str, body: str) -> dict | None:
    """Normalize Strata's native tool-call markup into an APE action.

    The model (qwen4 family) emits <tool_call><function=...><parameter=...>
    markup from its training format. This is response normalization at the
    protocol boundary — the same vocabulary, one representation.
    """
    name = func.lower()
    params = _extract_params(body)
    if "command" in params:
        action = {"action": "run", "command": params["command"]}
        if "timeout_s" in params:
            try:
                action["timeout_s"] = float(params["timeout_s"])
            except ValueError:
                pass
        return action
    if "old_text" in params and "new_text" in params and "path" in params:
        return {"action": "edit_file", "path": params["path"],
                "old_text": params["old_text"], "new_text": params["new_text"]}
    if "content" in params and "path" in params:
        return {"action": "write_file", "path": params["path"],
                "content": params["content"]}
    if "path" in params:
        action = {"action": "read_file", "path": params["path"]}
        for key in ("start_line", "end_line"):
            if key in params:
                try:
                    action[key] = int(params[key])
                except ValueError:
                    pass
        return action
    if name in ("claim_complete", "complete", "done", "finish"):
        return {"action": "claim_complete",
                "summary": params.get("summary") or body.strip()[:500]}
    if name in ("block", "blocked"):
        return {"action": "block",
                "reason": params.get("reason") or body.strip()[:500]}
    if name in ("noop", "idle", "wait"):
        return {"action": "noop"}
    if name == "decompose":
        raw = params.get("tasks", "")
        try:
            tasks = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return {"action": "decompose", "tasks": tasks}
    return None  # unknown function -> falls through to vocabulary rejection


class ActionParseError(Exception):
    pass


@dataclass
class Action:
    kind: str
    payload: dict
    raw_text: str = ""


def _extract_span(text: str) -> str | None:
    """First `{` through its string-aware matching `}`."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
    return text[start:]  # unbalanced: take the rest


def _repair_escapes(text: str) -> str:
    """Escape raw control characters inside JSON strings.

    The most common model failure: multi-line file content written with literal
    newlines inside a JSON string value.
    """
    out: list[str] = []
    in_str = False
    esc = False
    for c in text:
        if in_str:
            if esc:
                out.append(c)
                esc = False
            elif c == "\\":
                out.append(c)
                esc = True
            elif c == '"':
                in_str = False
                out.append(c)
            elif c == "\n":
                out.append("\\n")
            elif c == "\r":
                pass
            elif c == "\t":
                out.append("\\t")
            else:
                out.append(c)
        else:
            if c == '"':
                in_str = True
            out.append(c)
    return "".join(out)


def parse_action(text: str) -> Action:
    """Extract exactly one JSON action object from a model reply.

    Tolerates: fenced JSON, bare JSON, trailing prose, and raw control
    characters inside string values (repaired). Unknown `action` values are
    returned as-is so the structural gate can reject them explicitly.
    """
    candidates: list[str] = []
    for m in FENCE_RE.finditer(text):
        candidates.append(m.group(1))
    span = _extract_span(text)
    if span:
        candidates.append(span)
    stripped = text.strip()
    if stripped.startswith("{"):
        candidates.append(stripped)
    # Strata native tool-call markup: normalize before JSON parsing.
    if "<tool_call>" in text:
        m = TOOL_CALL_RE.search(text)
        if m:
            normalized = _tool_call_to_action(m.group(1), m.group(2))
            if normalized is not None:
                return Action(kind=str(normalized["action"]), payload=normalized,
                              raw_text=text)
            return Action(kind=m.group(1), payload={"tool_call": m.group(0)[:500]},
                          raw_text=text)
    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        for attempt in (cand, _repair_escapes(cand)):
            try:
                obj = json.loads(attempt)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and "action" in obj:
                kind = str(obj["action"])
                if kind not in KNOWN_ACTIONS:
                    # structural anti-recursion: unknown/spawn/delegate actions
                    # are rejected at the gate, never executed (AC-08).
                    return Action(kind=kind, payload=obj, raw_text=text)
                return Action(kind=kind, payload=obj, raw_text=text)
    raise ActionParseError(f"no JSON action found in reply "
                           f"({len(text)} chars): {text[:300]!r}")


@dataclass
class CycleOutcome:
    outcome: str  # complete | blocked | budget | stalled | gateway
    detail: str = ""
    cycles: int = 0
    last_action: str = ""


class AgentRuntime:
    def __init__(self, store: ProjectStore, strata: InferenceGateway,
                 engine: ExecutionBackend, policy):
        self.store = store
        self.strata = strata
        self.engine = engine
        self.policy = policy

    # ---------------------------------------------------------------- gate
    def gate(self, project: dict, task: dict, action: Action) -> tuple[bool, str]:
        """Structural + policy gate. The LLM proposes; the Orchestrator decides."""
        pid = project["id"]
        limits = self.policy.limits(pid)
        if action.kind not in KNOWN_ACTIONS:
            return False, (f"action '{action.kind}' not in protocol vocabulary "
                           f"(no spawning/delegation exists)")
        if action.kind == "run":
            cmd = str(action.payload.get("command") or "").strip()
            if not cmd:
                return False, "run action without command"
            timeout = float(action.payload.get("timeout_s") or 0)
            if timeout > float(limits["max_command_duration_s"]):
                return False, (f"command timeout {timeout}s exceeds policy "
                               f"max_command_duration_s")
        elif action.kind in ("read_file", "write_file", "edit_file"):
            path = str(action.payload.get("path") or "").strip()
            if not path:
                return False, f"{action.kind} without path"
            try:
                self.engine.resolve(path)
            except WorkspaceEscape as exc:
                return False, f"workspace jail: {exc}"
            if action.kind == "write_file" and "content" not in action.payload:
                return False, "write_file without content"
            if action.kind == "edit_file":
                if not str(action.payload.get("old_text") or ""):
                    return False, "edit_file without non-empty old_text"
                if "new_text" not in action.payload:
                    return False, "edit_file without new_text"
        elif action.kind == "decompose":
            tasks = action.payload.get("tasks")
            if not isinstance(tasks, list) or not tasks:
                return False, "decompose without tasks[]"
            depth = int(task.get("depth", 0)) + 1
            if depth > int(limits["max_decomposition_depth"]):
                return False, (f"decomposition depth {depth} exceeds policy "
                               f"max_decomposition_depth {limits['max_decomposition_depth']}")
            if self.store.count_tasks(pid) + len(tasks) > int(limits["max_tasks_per_project"]):
                return False, (f"decompose would exceed max_tasks_per_project "
                               f"{limits['max_tasks_per_project']}")
        return True, "ok"

    # ------------------------------------------------------------- actions
    def execute(self, project: dict, task: dict, action: Action,
                limits: dict) -> tuple[str, str]:
        """Execute an approved action. Returns (result_text, failure_signature|None)."""
        pid, tid = project["id"], task["id"]
        if action.kind == "run":
            timeout = min(float(action.payload.get("timeout_s") or 0)
                          or float(limits["max_command_duration_s"]),
                          float(limits["max_command_duration_s"]))
            result = self.engine.run(str(action.payload["command"]), task_id=tid,
                                     timeout_s=timeout)
            text = (f"exit={result.exit_code} duration={result.duration_s}s "
                    f"timed_out={result.timed_out}\n"
                    f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}")
            sig = None if result.ok else failure_signature(task["role"], action, text)
            return text, sig
        if action.kind == "read_file":
            try:
                start_line = action.payload.get("start_line")
                end_line = action.payload.get("end_line")
                if start_line is not None:
                    start_line = int(start_line)
                if end_line is not None:
                    end_line = int(end_line)
                content = self.engine.read_file(
                    str(action.payload["path"]), task_id=tid,
                    start_line=start_line, end_line=end_line)
                total_lines = content.count("\n") + (
                    1 if content and not content.endswith("\n") else 0)
                if len(content) > 16000:
                    body = (content[:16000]
                            + f"\n... [truncated at 16000/{len(content)} chars; "
                            f"{total_lines} lines total — use start_line/end_line]")
                else:
                    body = content
                return (f"--- {action.payload['path']} ({len(content)} chars, "
                        f"{total_lines} lines) ---\n{body}"), None
            except FileNotFoundError:
                return (f"FILE_NOT_FOUND: {action.payload['path']} does not exist "
                        f"yet. Create it with write_file if it is needed.", None)
            except WorkspaceEscape as exc:
                return f"WORKSPACE_ESCAPE: {exc}", failure_signature(task["role"], action)
        if action.kind == "edit_file":
            try:
                op = self.engine.edit_file(
                    str(action.payload["path"]),
                    str(action.payload["old_text"]),
                    str(action.payload["new_text"]),
                    task_id=tid)
                return f"edited {op.path} ({op.size} bytes, sha1={op.sha1[:12]})", None
            except FileNotFoundError:
                return (f"FILE_NOT_FOUND: {action.payload['path']} does not exist. "
                        f"Create it with write_file if it is needed.",
                        failure_signature(task["role"], action))
            except ValueError as exc:
                return f"EDIT_FAILED: {exc}", failure_signature(task["role"], action)
            except WorkspaceEscape as exc:
                return f"WORKSPACE_ESCAPE: {exc}", failure_signature(task["role"], action)
        if action.kind == "write_file":
            op = self.engine.write_file(str(action.payload["path"]),
                                        str(action.payload["content"]), task_id=tid)
            return f"wrote {op.path} ({op.size} bytes, sha1={op.sha1[:12]})", None
        if action.kind == "decompose":
            return self._decompose(project, task, action, limits)
        return "", None

    def _decompose(self, project: dict, task: dict, action: Action,
                   limits: dict) -> tuple[str, str]:
        pid = project["id"]
        depth = int(task.get("depth", 0)) + 1
        specs = action.payload["tasks"]
        title_to_id: dict[str, str] = {}
        created: list[str] = []
        errors: list[str] = []
        tx = (self.store.transaction()
              if hasattr(self.store, "transaction") else nullcontext())
        with tx:
            # pass 1: create tasks (no edges yet)
            for spec in specs:
                if not isinstance(spec, dict) or not spec.get("title"):
                    errors.append(f"task spec without title: {spec!r}"[:200])
                    continue
                new = self.store.add_task(
                    pid, str(spec["title"]), str(spec.get("role") or "developer"),
                    description=str(spec.get("description") or ""),
                    expected_outcome=str(spec.get("expected_outcome") or ""),
                    requirement_id=task.get("requirement_id"),
                    parent_id=task["id"], depth=depth,
                    test_command=spec.get("test_command") or task.get("test_command"))
                title_to_id[str(spec["title"])] = new["id"]
                created.append(new["id"])
            # pass 2: resolve dependency edges (titles from this batch or existing ids)
            for spec in specs:
                if not isinstance(spec, dict) or not spec.get("title"):
                    continue
                new_id = title_to_id.get(str(spec["title"]))
                if new_id is None:
                    continue
                for dep in spec.get("depends_on") or []:
                    existing = self.store.get_task(str(dep))
                    dep_id = title_to_id.get(str(dep)) or (
                        str(dep)
                        if (existing and existing.get("project_id") == pid)
                        else None)
                    if dep_id is None:
                        errors.append(f"unknown dependency {dep!r} for {spec['title']!r}")
                    else:
                        self.store.add_dep(new_id, dep_id)
            # pass 3: validate the whole project DAG with the new edges
            all_tasks = self.store.list_tasks(pid)
            all_deps = self.store.all_deps(pid)
            dag_errors = dag.validate_dag(
                all_tasks, all_deps,
                int(limits["max_decomposition_depth"]),
                int(limits["max_tasks_per_project"]))
            if dag_errors:
                # roll back created tasks (delete deps + tasks)
                for cid in created:
                    self.store.execute("DELETE FROM task_deps WHERE task_id=? OR depends_on=?",
                                       (cid, cid))
                    self.store.execute("DELETE FROM tasks WHERE id=?", (cid,))
                self.store.add_event(pid, task["id"], "decompose_rejected",
                                     {"errors": dag_errors, "created": created})
                return ("DECOMPOSE_REJECTED:\n" + "\n".join(dag_errors)), \
                    failure_signature(task["role"], action, "dag")
        self.store.add_event(pid, task["id"], "decompose",
                             {"created": created, "depth": depth})
        return (f"decomposed into {len(created)} tasks: {', '.join(created)}"
                + (f"\nnotes: {'; '.join(errors)}" if errors else "")), None

    # ----------------------------------------------------------------- loop
    def run_task(self, project: dict, task: dict, limits: dict,
                 retry_note: str = "",
                 should_stop: Callable[[], str] | None = None) -> CycleOutcome:
        pid, tid = project["id"], task["id"]
        role = task["role"]
        tracker = NoProgressTracker(int(limits["no_progress_threshold"]))
        stall_recoveries = 0
        start = time.monotonic()
        max_calls = int(limits["max_model_calls_per_task"])
        max_project_calls = int(limits["max_model_calls_per_project"])
        max_duration = float(limits["max_task_duration_s"])
        last_result = retry_note
        cycles = 0

        requirements = self.store.list_requirements(pid)
        siblings = [t for t in self.store.list_tasks(pid) if t["id"] != tid]

        while cycles < max_calls:
            # ---- control check
            if should_stop is not None:
                stop_reason = should_stop()
                if stop_reason in ("paused", "stopped"):
                    return CycleOutcome(stop_reason,
                                        f"control requested: {stop_reason}",
                                        cycles, "control")
            # ---- budgets
            task_calls = self.policy.bump(pid, f"calls:task:{tid}")
            proj_calls = self.policy.bump(pid, "calls:project")
            if task_calls > max_calls:
                return CycleOutcome("budget", f"task model-call budget {max_calls} exhausted",
                                    cycles, "budget")
            if proj_calls > max_project_calls:
                return CycleOutcome("budget", f"project model-call budget {max_project_calls} exhausted",
                                    cycles, "budget")
            elapsed = time.monotonic() - start
            if elapsed > max_duration:
                return CycleOutcome("budget", f"task duration {elapsed:.0f}s exceeds {max_duration:.0f}s",
                                    cycles, "budget")

            # ---- context + inference
            events = self.store.recent_events(pid, tid, limit=15)
            used = self.policy.counter(pid, f"calls:task:{tid}")
            budget_note = (
                f"Model calls used on this task: {used}/{max_calls}. "
                f"When the expected outcome above is met and you have executed "
                f"the verification yourself, choose claim_complete. Do not "
                f"spend cycles re-reading files you already know.")
            context = build_user_context(project, task, requirements, events,
                                         last_result=last_result, siblings=siblings,
                                         budget_note=budget_note)
            messages = [
                {"role": "system", "content": system_prompt(role)},
                {"role": "user", "content": context},
            ]
            # context sufficiency check (mission §11 scenario 9): rough token
            # estimate (4 chars/token) against the gateway's real context limit.
            est_tokens = (len(messages[0]["content"]) + len(messages[1]["content"])) // 4
            ctx_limit = int(limits["max_context_tokens"])
            if est_tokens > ctx_limit * 0.95:
                self.store.add_event(pid, tid, "context_insufficient",
                                     {"estimated_tokens": est_tokens,
                                      "limit": ctx_limit})
                return CycleOutcome(
                    "context",
                    f"estimated {est_tokens} tokens vs context limit {ctx_limit}",
                    cycles, "context")
            diff_before = self.engine.diff_hash()
            try:
                result = self.strata.chat(
                    messages,
                    max_tokens=int(limits["max_output_tokens"]),
                    temperature=float(limits["temperature"]))
            except GatewayError as exc:
                self.store.log_inference(pid, tid, role, None, None, None, None,
                                         "timeout" if "exceeded" in str(exc) or "cancel" in str(exc) else "error",
                                         str(exc)[:500])
                self.store.add_event(pid, tid, "gateway_error", {"error": str(exc)[:1000]})
                sig = failure_signature(role, {"action": "inference"}, str(exc))
                tracker.record(NoProgressTracker.compute(
                    self.store, project, task, diff_before, "", sig))
                if tracker.threshold and len(tracker.history) >= 2 * tracker.threshold:
                    return CycleOutcome("gateway", str(exc)[:500], cycles, "inference")
                last_result = f"[inference failed] {exc}"
                cycles += 1
                continue
            self.store.log_inference(pid, tid, role, result.model,
                                     result.prompt_tokens, result.completion_tokens,
                                     result.latency_ms, "ok")
            self.store.add_event(pid, tid, "inference", {
                "model": result.model, "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "finish_reason": result.finish_reason, "latency_ms": result.latency_ms})
            cycles += 1

            # ---- parse
            try:
                action = parse_action(result.content)
            except ActionParseError as exc:
                self.store.add_event(pid, tid, "parse_error", {"error": str(exc)[:800],
                                                               "reply": result.content[-800:]})
                last_result = f"[parse error] {exc}"
                fp = NoProgressTracker.compute(self.store, project, task,
                                               self.engine.diff_hash(), "", "parse_error")
                if tracker.record(fp):
                    return CycleOutcome("stalled", "repeated parse errors, no progress",
                                        cycles, "parse_error")
                continue
            if action.kind not in KNOWN_ACTIONS:
                self.store.add_event(pid, tid, "action_rejected",
                                     {"action": action.kind,
                                      "reason": ("not in protocol vocabulary — no "
                                                 "spawning/delegation exists"),
                                      "payload": str(action.payload)[:500]})
                last_result = (f"[rejected] action '{action.kind}' is not in the protocol "
                               f"vocabulary. Allowed: {', '.join(sorted(KNOWN_ACTIONS))}. "
                               f"Propose one of those.")
                continue

            # ---- terminal actions
            if action.kind == "claim_complete":
                summary = str(action.payload.get("summary") or "")
                self.store.add_event(pid, tid, "claim_complete", {"summary": summary})
                return CycleOutcome("complete", summary, cycles, "claim_complete")
            if action.kind == "block":
                reason = str(action.payload.get("reason") or "")
                self.store.add_event(pid, tid, "agent_block", {"reason": reason})
                return CycleOutcome("blocked", reason, cycles, "block")

            # ---- gate + execute
            ok, why = self.gate(project, task, action)
            if not ok:
                self.store.add_event(pid, tid, "action_rejected",
                                     {"action": action.kind, "reason": why})
                last_result = f"[rejected by policy gate] {why}"
                fp = NoProgressTracker.compute(self.store, project, task,
                                               self.engine.diff_hash(), "", action_fingerprint(action))
                if tracker.record(fp):
                    return CycleOutcome("stalled", f"policy-gate loop: {why}", cycles, why)
                continue

            try:
                result_text, fail_sig = self.execute(project, task, action, limits)
            except Exception as exc:  # noqa: BLE001 — containment: an action
                # error must never kill the orchestrator; the agent sees it.
                self.store.add_event(pid, tid, "action_error",
                                     {"action": action.kind,
                                      "error": f"{type(exc).__name__}: {exc}"[:800]})
                result_text = (f"[action error] {type(exc).__name__}: {exc}")
                fail_sig = failure_signature(task["role"], action, str(exc))
            self.store.add_event(pid, tid, f"action:{action.kind}",
                                 {"summary": result_text[:600]})

            # ---- progress evaluation
            diff_after = self.engine.diff_hash()
            changed = diff_before != diff_after
            test_state = ""
            ev = self.store.task_evidence(tid, kind="test_run")
            if ev:
                test_state = str(ev[-1]["passed"]) + str(ev[-1]["id"])
            fp = NoProgressTracker.compute(self.store, project, task, diff_after,
                                           test_state, action_fingerprint(action))
            stalled = tracker.record(fp, diff_hash=diff_after,
                                     test_state=test_state)

            # checkpoint on measurable change
            if changed:
                commit = self.engine.commit_all(
                    f"ape checkpoint: {task['title'][:60]} [{tid} cycle {cycles}]",
                    task_id=tid)
                self.store.add_checkpoint(pid, tid, commit,
                                          f"cycle {cycles}, action={action.kind}")

            if stalled:
                self.store.add_event(pid, tid, "no_progress",
                                     {"fingerprint": fp, "cycles": cycles})
                if stall_recoveries == 0:
                    stall_recoveries += 1
                    tracker.history.clear()
                    tracker.read_only_streak = 0
                    last_result = ("[no-progress detector] Two consecutive cycles produced no "
                                   "measurable change. One bounded recovery attempt is allowed: "
                                   "diagnose the blocker and take a DIFFERENT action, or block "
                                   "with a reason.")
                    self.store.add_event(pid, tid, "recovery_attempt",
                                         {"kind": "no_progress", "attempt": 1})
                    continue
                commit = self.engine.commit_all(f"ape stall checkpoint [{tid}]", task_id=tid)
                self.store.add_checkpoint(pid, tid, commit, "stall checkpoint")
                return CycleOutcome("stalled", f"no progress for {cycles} cycles",
                                    cycles, fp)

            last_result = result_text

        return CycleOutcome("budget", f"task model-call budget {max_calls} exhausted",
                            cycles, "call_limit")
