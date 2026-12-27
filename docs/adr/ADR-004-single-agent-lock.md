# ADR-004 — Single-agent execution via file lock + orchestrator scheduling

Status: Accepted · 2026-12-27

## Context
Absolute constraint: exactly one active LLM agent, one execution at a time, no
nested/subagents, no swarm. Strata physically has 1 slot; the risk is APE logic
violating the constraint.

## Decision
- The **Orchestrator is the only scheduler** and the only lock acquirer.
- `<data_dir>/agent.lock`: JSON `{pid, host, task_id, role, acquired_at,
  heartbeat_at}`, written atomically (temp + rename). Acquire fails while held
  by a live pid; stale locks (dead pid or heartbeat older than
  `lock_stale_s`) are reclaimed with a recorded recovery event.
- Roles are instruction sets selected per task, loaded into the same runtime —
  role switching never spawns.
- The action protocol contains no spawn/delegate action; anything else is
  rejected at the policy gate (structural guarantee, tested).

## Consequences
- A second concurrent executor (even accidental, e.g. two `ape run` processes)
  gets `LockHeldError` — proven by test AC-06.
- Heartbeat lets a crashed APE's lock be reclaimed without manual cleanup.
