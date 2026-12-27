# APE v2.0 — Architecture RFC

Status: Accepted (built against the verified environment in `environment-audit.md`).
Scope: Autonomous Project Executor — one LLM agent, one task at a time, Strata as the
exclusive inference gateway, persistent state, bounded autonomy.

## 1. Overview

APE accepts a software project objective, decomposes it into a task DAG, and drives a
single sequential agent through architecture → research → development → testing →
review → verification until every mandatory task has evidence-backed completion.

Three layers, strict authority order:

1. **Orchestrator (authority).** Owns scheduling, state machine, locks, budgets,
   retries, checkpoints. The LLM proposes; the Orchestrator decides.
2. **Agent Runtime (proposal).** One runtime, six roles (Architect, Researcher,
   Developer, Tester, Reviewer, Verifier). Roles are instruction sets loaded into the
   same runtime — never separate agents.
3. **Engines (deterministic).** Strata adapter, execution engine, verification engine,
   anti-recursion engine, anti-slop engine. No LLM in these paths.

```
┌─────────────────────────────────────────────────────────────┐
│                        ape CLI                              │
├─────────────────────────────────────────────────────────────┤
│  Intake ──► Orchestrator ◄──► Policy (budgets, limits)      │
│               │  │                                          │
│   ┌───────────┘  └───────────┐                              │
│   ▼                          ▼                              │
│  Store (SQLite)      Agent Lock (file, pid+heartbeat)       │
│  tasks/DAG/events/   single writer at a time                │
│  evidence/checkpoints                                       │
├─────────────────────────────────────────────────────────────┤
│  Sequential Agent Runtime (1 agent, 6 roles)                │
│   context builder ──► action protocol ──► policy gate        │
├───────────────┬─────────────────────────────────────────────┤
│  Strata       │  Execution Engine                           │
│  Adapter      │  shell / files / git, workspace jail        │
│  (HTTP,       │  stdout/stderr/exit/duration/changed files  │
│  timeout,     ├─────────────────────────────────────────────┤
│  cancel,      │  Verification Engine (evidence, false-      │
│  usage)       │  completion detection)                      │
├───────────────┴─────────────────────────────────────────────┤
│  Anti-Recursion Engine        Anti-Slop Engine              │
│  cycles/depth/retry/no-       traceability/quality gate/    │
│  progress/budgets             scope control                 │
└─────────────────────────────────────────────────────────────┘
              │
              ▼
      Strata gateway :8080 (llama.cpp-compatible /v1)
```

## 2. Components

### 2.1 Project Intake (`ape/intake.py`)
Receives objective + workspace, inspects the repo (git state, file inventory,
toolchain detection), records requirements and acceptance criteria, creates the
project row and the initial task graph. Ambiguous destructive actions are rejected
and recorded as open questions, not executed.

### 2.2 Persistent State (`ape/store.py`, `ape/db.py`)
SQLite (WAL) at `<data_dir>/ape.db`. Tables: `projects`, `requirements`, `tasks`,
`task_deps`, `task_transitions`, `events`, `evidence`, `checkpoints`,
`inference_calls`, `error_signatures`, `policy`, `conversations`. Git provides
content checkpoints (commits in the project workspace); SQLite provides control
state. Conversation history is never the source of truth — every resumable fact is
a row. Survives harness restart, APE restart, inference interruption.

### 2.3 Task DAG (`ape/dag.py`)
Tasks with `depends_on` edges, validated at insertion and before execution:
self-dependency rejected, cycles rejected (Kahn's algorithm), decomposition depth
≤ policy `max_depth` (default 3), total tasks ≤ `max_tasks` (default 100), every
task carries a measurable `expected_outcome`. Decomposition is an agent-proposed
action the Orchestrator validates — the LLM cannot create tasks outside it.

### 2.4 Task State Machine (`ape/fsm.py`)
`PENDING → READY → RUNNING → {TESTING → REVIEWING → VERIFYING} → COMPLETED`,
plus `FAILED`, `BLOCKED`, `RECOVERING`, `CANCELLED`. Legal-transition table, every
transition persisted with reason. COMPLETED requires at least one verification
evidence row; a FAILED task cannot silently become COMPLETED (must pass through
RECOVERING with a justified retry, or BLOCKED).

### 2.5 Single-Agent Lock (`ape/lockfile.py`)
`<data_dir>/agent.lock` holding `{pid, host, task_id, acquired_at, heartbeat}`.
Acquire is atomic (create-with-exclusive); stale locks (dead pid or heartbeat older
than policy) are reclaimable with a recorded recovery event. The Orchestrator is the
only acquirer. Proof: a second acquire attempt while held fails (test AC-06).

### 2.6 Strata Adapter (`ape/strata.py`)
Stdlib `urllib` HTTP client over the verified llama.cpp-compatible API:
`GET /health`, `GET /v1/models`, `POST /v1/chat/completions`. Timeout + cancellation
(thread-based, aborts the request), explicit `GatewayUnavailable`/`GatewayTimeout`/
`GatewayError` failures, per-call logging (tokens, latency, finish reason, errors),
context accounting against `max_model_len`. Base URL and key from config/env —
never silently falls back to any other gateway.

### 2.7 Execution Engine (`ape/execeng.py`)
Shell commands, file read/write, git operations, all inside a workspace jail
(resolved-path containment check). Records command, cwd, exit code, duration,
stdout/stderr (bounded), changed files. Destructive-pattern commands are logged.
Every operation carries the task id that authorized it.

### 2.8 Verification Engine (`ape/verify.py`)
Deterministic: runs declared verification commands, parses test output, inspects
git diffs, checks acceptance criteria and evidence presence. A model claim of
completion without matching evidence is rejected (AC-16).

### 2.9 Conversation Lifecycle Manager (`ape/convlifecycle.py`)
Persists handoff records (conversation/session id, project id, last task, resume
payload) in SQLite. Recovery reconstructs working context from persisted artifacts,
so the same project identity survives conversation changes. DSH-side conversation
creation is investigated via the runtime API; what is not provable is labeled
unverified (see ADR-07).

## 3. Action Protocol

The agent's reply must contain one JSON object (bare or fenced):

| Action | Payload | Policy gate |
|---|---|---|
| `run` | `command`, optional `timeout_s` | command recorded; duration cap; workspace cwd |
| `read_file` / `write_file` | `path`, (`content`) | jail check; write recorded |
| `decompose` | `tasks[]` with `depends_on` | DAG validation, depth/task caps |
| `claim_complete` | `summary` | → TESTING → REVIEWING → VERIFYING |
| `block` | `reason` | → BLOCKED with recorded reason |
| `noop` | — | counts toward no-progress |

Any other action (e.g. `spawn_agent`, `delegate`) is **rejected by the protocol
gate** and recorded — the anti-recursion engine's structural guarantee (AC-08).

## 4. Anti-Recursion Engine

- **Structural:** no spawn/delegate action exists in the protocol; unknown actions
  rejected; Orchestrator is the sole scheduler; lock serializes execution.
- **DAG:** cycle detection pre-execution; depth ≤ 3; tasks ≤ 100.
- **Retry budget:** ≤ 2 retries per failure signature; a retry requires a changed
  diagnosis/corrective action (signature includes the attempted command);
  exhaustion → BLOCKED.
- **No-progress detector:** tracks state changes, git diff hashes, test-result
  changes, error signatures, completed subtasks. Two consecutive cycles with no
  measurable change, or a repeated error signature without change, or a repeated
  action → stop cycle, checkpoint, diagnose, one bounded recovery attempt, else
  BLOCKED. Long builds are protected by per-operation timeouts, not by the detector.
- **Budgets:** model calls per task/project, task duration, command duration,
  retries, depth — all in the `policy` table, persisted with the project.

## 5. Anti-Slop Engine

- **Traceability:** every task maps to a requirement and expected outcome; unmapped
  changed files are flagged by the quality gate.
- **Quality gate (pre-completion):** diff inspection, unused/undeclared dependency
  detection, duplicate-block heuristic, hardcoded-secret scan, TODO/FIXME scan,
  fake/skipped-test scan, unrelated-file scan.
- **Scope control:** file writes outside the task's declared scope are flagged;
  architecture changes require an ADR note (recorded as an event).
- **Documentation integrity:** docs are checked against reality by the Verifier
  role's deterministic checks (declared commands must actually run).

## 6. Security Model

- APE services bind loopback; Strata base URL is operator-configured (currently
  LAN-bound by Strata itself — pre-existing, documented, not widened by APE).
- Workspace jail on every file operation; commands run with cwd inside the workspace.
- Network: APE makes outbound calls only to the configured Strata URL.
- Secrets: API key from env/config file outside the repo; never in logs (redacted).
- Destructive operations recorded in `events`.
- Production deployment requires an explicit `--approve-deploy` flag (pilot scope).

## 7. Failure and Recovery

Crash at any point → next `ape run` reloads SQLite, reclaims stale locks, finds the
active task in RUNNING/RECOVERING, and resumes from the last checkpoint (task state,
git commit, event log). Strata down → adapter fails explicitly, task enters
RECOVERING with bounded attempts, other eligible tasks continue if safe.

## 8. Deliverable Layout

```
E:\job\ape\
  ape\           # package (stdlib only)
  tests\         # unittest suite + 14 scenarios
  docs\          # this RFC, ADRs, audit, reports
  pilot\         # E2E pilot target workspace (created by APE intake)
  data\          # ape.db, agent.lock (runtime, gitignored)
```