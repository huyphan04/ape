# ADR-003 — SQLite for control state, Git for content checkpoints

Status: Accepted · 2026-12-27

## Context
Project state must survive context reset, conversation reset, harness restart,
APE restart, and inference interruption. Candidates evaluated: SQLite, Git,
JSON files.

## Decision
- **SQLite** (`<data_dir>/ape.db`, WAL mode): projects, requirements, tasks,
  task_deps, task_transitions, events, evidence, checkpoints, inference_calls,
  error_signatures, policy, conversations. Single file, transactional, queryable,
  stdlib driver.
- **Git** in the project workspace: content checkpoints (commits at task
  boundaries and before risky operations). `checkpoints` rows reference commit SHAs.
- JSON files rejected: no transactions, no queryability, race-prone.

## Consequences
- Recovery = reload DB + `git checkout`/`git log` inspection; conversation
  history is never the source of truth.
- Migrations are versioned rows in `schema_version` inside the DB.
