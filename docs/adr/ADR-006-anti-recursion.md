# ADR-006 — Anti-recursion: structural + budgetary + no-progress

Status: Accepted · 2026-12-27

## Context
Autonomous loops fail by recursing (nested agents, cyclic task graphs, unbounded
decomposition) or thrashing (repeated failed commands, no-progress cycles).

## Decision — three independent layers
1. **Structural** (`dag.py`, protocol gate): cycle detection before execution,
   self-edge rejection, depth ≤ 3, tasks ≤ 100, no spawn/delegate action exists.
2. **Budgetary** (`policy` table): model calls per task/project, task duration,
   command duration, retries per failure signature (≤ 2, retry must change the
   diagnosis), no-progress threshold (2 cycles). Exhaustion → safe stop +
   checkpoint + BLOCKED (or continue independent tasks when safe).
3. **No-progress detector** (`antirecursion.py`): per-cycle fingerprint of
   (state, git diff hash, test results, error signatures, completed subtasks).
   Two identical consecutive fingerprints → stop, checkpoint, diagnose, one
   bounded recovery attempt, else BLOCKED. Operation timeouts keep long builds
   from being misread as loops.

## Consequences
- Every scenario in §11 of the mission spec maps to a test in
  `tests/test_scenarios.py`.
- Failure signatures = hash(role + action kind + target); a retry with the same
  signature and no changed diagnosis is rejected as unjustified.
