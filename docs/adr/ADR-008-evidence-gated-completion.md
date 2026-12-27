# ADR-008 — Evidence-gated task completion

Status: Accepted · 2026-12-27

## Context
LLMs claim completion. Mission AC-16/AC-21: a model-generated explanation is not
verification evidence; COMPLETED requires proof.

## Decision
- `claim_complete` moves the task RUNNING → TESTING → REVIEWING → VERIFYING:
  - **TESTING**: run the project's declared test command(s); parse exit codes
    and output; store as `evidence(kind=test_run)`.
  - **REVIEWING**: anti-slop quality gate (diff, deps, secrets, TODOs, fake
    tests, unrelated files); store findings.
  - **VERIFYING**: verification engine checks acceptance criteria, evidence
    presence, git diff sanity; store `evidence(kind=verification)`.
- COMPLETED is written **only** if ≥1 passing verification evidence row exists
  for the task; otherwise FAILED with the gap recorded.
- Project completion: all mandatory tasks COMPLETED with evidence + all
  mandatory acceptance criteria passing.

## Consequences
- A claim without test evidence is rejected deterministically (scenario 11).
- Verifier role instructions describe *how to gather* evidence; the engine
  decides *whether* it suffices.
