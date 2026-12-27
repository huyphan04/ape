# APE v2.0 — Architecture Diagrams

## 1. Component diagram

```mermaid
graph TB
    CLI[ape CLI<br/>init/run/status/tasks/events/policy/recover/doctor/verify/handoff]

    subgraph CONTROL[Control plane]
        ORCH[Orchestrator<br/>authority: scheduling, state,<br/>lock, budgets, retries, checkpoints]
        INTAKE[Intake<br/>repo inspection, requirements,<br/>initial task graph]
        POLICY[Policy<br/>effective limits per project]
        LOCK[Agent Lock<br/>pid + heartbeat file]
    end

    subgraph AGENT[Agent plane — ONE agent, six roles]
        RT[Sequential Agent Runtime<br/>architect/researcher/developer/<br/>tester/reviewer/verifier]
        GATE[Policy Gate<br/>vocabulary, jail, caps]
        PROTO[Action Protocol<br/>run/read/write/decompose/<br/>claim_complete/block/noop]
    end

    subgraph ENGINES[Deterministic engines]
        EXEC[Execution Engine<br/>shell/files/git, workspace jail]
        VERR[Verification Engine<br/>evidence checks]
        AR[Anti-Recursion<br/>DAG, retries, no-progress, budgets]
        AS[Anti-Slop<br/>quality gate]
    end

    subgraph STORE[Persistence]
        DB[(SQLite ape.db<br/>projects/tasks/deps/transitions/<br/>events/evidence/checkpoints/<br/>inference/errors/policy/counters/<br/>conversations)]
        GIT[(Git workspace<br/>content checkpoints)]
    end

    ADAPTER[Strata Adapter<br/>health/models/chat<br/>timeout/cancel/usage]
    STRATA[Strata Gateway :8080<br/>llama.cpp-compatible /v1<br/>qwen4-35b-a3b-ad-uncensored-iq3_s]

    CLI --> ORCH
    CLI --> INTAKE
    INTAKE --> DB
    ORCH --> POLICY
    ORCH --> LOCK
    ORCH --> DB
    ORCH --> RT
    ORCH --> VERR
    ORCH --> AS
    RT --> PROTO --> GATE
    RT --> ADAPTER
    GATE --> EXEC
    EXEC --> GIT
    ADAPTER --> STRATA
    ORCH --> AR
    VERR --> DB
    AR --> DB
```

## 2. Task state machine

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> READY: deps satisfied
    READY --> RUNNING: orchestrator start
    RUNNING --> TESTING: claim_complete
    RUNNING --> RECOVERING: failure w/ retry
    RUNNING --> FAILED: stall/budget/gateway
    RUNNING --> BLOCKED: agent block
    TESTING --> REVIEWING: tests passed
    TESTING --> FAILED: tests failed
    TESTING --> RUNNING: retry path
    REVIEWING --> VERIFYING: quality gate passed
    REVIEWING --> FAILED: gate errors
    VERIFYING --> COMPLETED: verification evidence
    VERIFYING --> FAILED: verification failed
    FAILED --> RECOVERING: retry authorized
    RECOVERING --> RUNNING: retry attempt
    FAILED --> BLOCKED: retries exhausted
    READY --> BLOCKED
    BLOCKED --> READY: manual unblock
    COMPLETED --> [*]
    PENDING --> CANCELLED
    CANCELLED --> [*]
```

COMPLETED is reachable **only** from VERIFYING (ADR-008) — a claim without
evidence cannot complete a task.

## 3. Single-task execution sequence

```mermaid
sequenceDiagram
    participant O as Orchestrator
    participant L as Lock
    participant R as Agent Runtime
    participant S as Strata Adapter
    participant G as Strata
    participant E as Execution Engine
    participant D as SQLite

    O->>D: refresh_ready, next_ready
    O->>L: acquire(task, role)
    O->>R: run_task(project, task)
    loop per cycle (<= max_model_calls_per_task)
        R->>D: budget check (counters)
        R->>R: build context (role + task + events)
        R->>S: chat(messages)
        S->>G: POST /v1/chat/completions
        G-->>S: action JSON (+usage, timings)
        S-->>R: InferenceResult
        R->>D: log_inference
        R->>R: parse_action
        R->>R: policy gate (vocabulary/jail/caps)
        R->>E: execute (run/file/decompose)
        E->>D: record event (command/file/git)
        R->>R: progress fingerprint
        R->>D: checkpoint (git commit + row)
    end
    R-->>O: CycleOutcome
    O->>D: completion pipeline:<br/>TESTING -> REVIEWING -> VERIFYING
    O->>D: evidence rows
    O->>L: release
```

## 4. Anti-recursion layers

```mermaid
graph LR
    A[LLM proposes action] --> B{Structural}
    B -->|spawn/delegate/unknown| X[REJECTED + recorded]
    B -->|known| C{DAG validation}
    C -->|cycle/depth/cap| Y[DECOMPOSE_REJECTED + rollback]
    C -->|valid| D[Execute]
    D --> E{Progress fingerprint}
    E -->|2x identical| F[no_progress: checkpoint,<br/>diagnose, 1 recovery attempt]
    F -->|still stalled| G[FAILED -> retry budget]
    E -->|changed| H[Continue]
    G --> I{RetryBudget}
    I -->|>2 same signature<br/>or unchanged diagnosis| J[BLOCKED]
    I -->|justified| K[RECOVERING -> RUNNING]
```