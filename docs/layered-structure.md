# APE v2.1 — Layered Clean Structure Design

Status: accepted design; migration executed 2026-12-28 — `check_layers.py` clean
(exit 0), 125 tests green (`data/test-run-v21-layered.txt`). Scope: code
organization only. API contract
(`docs/api-contract.md`), schema v2, lock semantics, budgets, state machine, and
engines behave identically before and after the move. ADR-011 records the
decision; `scripts/check_layers.py` enforces it.

## 1. Problem

The `ape/` package is flat: 22 modules sit side by side and the layers are
implicit. Concretely:

- `server.py` (29 KB) mixes delivery (HTTP handler, WS framing, static files),
  broker (event poll loop), and application (ExecutionRunner) concerns.
- Application and domain code import adapters directly: `agent.py` imports
  `ape.strata` and `ape.execeng`; `orchestrator.py` imports `ape.store`,
  `ape.lockfile`, `ape.strata`, `ape.execeng`; `intake.py`, `control.py`,
  `convlifecycle.py`, `verify.py` import `ape.store` or `ape.execeng`.
- Nothing stops a domain module from importing `ape.delivery`, and nothing
  tells which layer a new module belongs in.

The v2.1 mission requires the same Orchestrator, lock, policies, and budgets
under two interfaces. That consistency is an architectural property, so the
boundaries must be structural, not conventional.

## 2. Layer model

Dependencies point inward only. Outer layers know the shape of inner ones;
inner layers never know the shape of outer ones.

```mermaid
graph TB
    subgraph L5["L5 — delivery (transports)"]
        SRV[delivery/server.py<br/>REST + WS + static]
        CLI2[delivery/cli.py<br/>direct + client mode]
        CLIP[delivery/client.py<br/>ApiClient]
        WEBD[web/ — dashboard]
    end
    subgraph L4["L4 — app (use cases)"]
        ORC[app/orchestrator.py]
        AGT[app/agent.py]
        INT[app/intake.py]
        CTL[app/control.py]
        CVL[app/convlifecycle.py]
        VRF[app/verify.py]
        ASL[app/antislop.py]
        RUN[app/runner.py]
    end
    subgraph L3["L3 — domain (rules, entities, ports)"]
        FSM[fsm] --- DAG[dag] --- AR[antirecursion] --- ROL[roles] --- POL[policy] --- PRT[ports]
    end
    subgraph L1["L1/L2 — infra (adapters implementing ports)"]
        STO[infra/store.py + db.py]
        STR[infra/strata.py]
        EXE[infra/execeng.py]
        LCK[infra/lockfile.py]
    end
    L5 --> L4
    L4 --> L3
    L4 -. ports .-> L1
    L3 -. ports .-> L1
    L5 -. WS broker reads events .-> STO
```

| Layer | Directory | May import | Role |
|---|---|---|---|
| L5 delivery | `ape/delivery/` | anything | Transports: HTTP/WS handler, CLI, API client, static dashboard. Knows HTTP, argparse, urllib. |
| L4 app | `ape/app/` | app, domain | Use cases: orchestration, agent runtime, intake, control plane, conversation lifecycle, verification, quality gate, execution runner. |
| L3 domain | `ape/domain/` | domain only | Rules and entities: task state machine, DAG validation, retry/no-progress budgets, role prompts, policy limits, port protocols. No I/O outside ports. |
| L1 infra | `ape/infra/` | infra, domain | Adapters: SQLite store, Strata gateway client, execution engine, lock file. Implements ports. |

Ports live in `ape/domain/ports.py` as `typing.Protocol` classes. App code
depends on the protocol; infra code satisfies it. That is the only structural
change: `agent.py`, `orchestrator.py`, and friends reference `ape.domain.ports`
types instead of concrete adapters.

## 3. Dependency rules

- **R1** — `domain/*` imports domain modules and stdlib only. No app, infra,
  or delivery import. (`policy.py` keeps its config-file read: limits are
  domain values loaded at startup, documented as a boundary exception.)
- **R2** — `app/*` imports app, domain, and port protocols. No direct adapter
  import (`ape.store`, `ape.strata`, `ape.execeng`, `ape.lockfile`).
- **R3** — `infra/*` imports infra, domain, and port protocols. No app or
  delivery import. Adapters may reuse domain types (e.g. `TaskState` in the
  store's transition legality check).
- **R4** — `delivery/*` imports anything. Delivery is the outermost adapter;
  `server.py` composes app services, `cli.py` may drive the orchestrator
  directly (v2.0 operator fallback mode).

`__init__.py` and `__main__.py` at the package root are entry points and count
as delivery.

## 4. Target tree

```
ape/
├── __init__.py            # __version__
├── __main__.py            # python -m ape -> delivery.cli:main
├── domain/
│   ├── __init__.py
│   ├── fsm.py             # TaskState, LEGAL_TRANSITIONS, is_legal (pure)
│   ├── dag.py             # build_graph, find_cycle, validate_dag, topo_order (pure)
│   ├── antirecursion.py   # RetryBudget, NoProgressTracker, signatures (pure)
│   ├── roles.py           # system_prompt, build_user_context (pure)
│   ├── policy.py          # Policy limits, load_config, strata_api_key
│   └── ports.py           # ProjectStore, InferenceGateway, ExecutionBackend,
│                          #   AgentLock protocols
├── app/
│   ├── __init__.py
│   ├── orchestrator.py    # scheduling, lock, budgets, completion gate
│   ├── agent.py           # AgentRuntime: context -> inference -> action -> gate
│   ├── intake.py          # create_project, toolchain detection, DAG seeding
│   ├── control.py         # ControlPlane: desired state + command history
│   ├── convlifecycle.py   # ConversationLifecycle
│   ├── verify.py          # VerificationEngine: evidence checks
│   ├── antislop.py        # quality_gate findings
│   └── runner.py          # ExecutionRunner (extracted from server.py)
├── infra/
│   ├── __init__.py
│   ├── store.py           # Store: SQLite adapter for ProjectStore
│   ├── db.py              # schema DDL + migrate (schema v2)
│   ├── strata.py          # StrataAdapter: InferenceGateway implementation
│   ├── execeng.py         # ExecutionEngine: ExecutionBackend implementation
│   └── lockfile.py        # LockFile: AgentLock implementation
└── delivery/
    ├── __init__.py
    ├── server.py          # ApeServer, ApeHandler, WS framing, EventBroker
    ├── cli.py             # ape CLI (direct + client mode)
    └── client.py          # ApiClient (CLI client mode)
```

`web/` stays at the repo root and is served by `delivery/server.py` as static
files. `tests/`, `scripts/`, `pilot/`, `data/` are unchanged in placement.

## 5. Module mapping

| Current (flat) | Target | Layer | Note |
|---|---|---|---|
| `__init__.py` | `__init__.py` | entry | version string |
| `__main__.py` | `__main__.py` | entry | delegates to `delivery.cli:main` |
| `fsm.py` | `domain/fsm.py` | domain | pure |
| `dag.py` | `domain/dag.py` | domain | pure |
| `antirecursion.py` | `domain/antirecursion.py` | domain | pure |
| `roles.py` | `domain/roles.py` | domain | pure |
| `policy.py` | `domain/policy.py` | domain | config read is the R1 exception |
| — | `domain/ports.py` | domain | new; protocols extracted from adapter call sites |
| `orchestrator.py` | `app/orchestrator.py` | app | authority; samples control between tasks |
| `agent.py` | `app/agent.py` | app | runtime; six roles, one agent |
| `intake.py` | `app/intake.py` | app | project creation use case |
| `control.py` | `app/control.py` | app | desired-state plane |
| `convlifecycle.py` | `app/convlifecycle.py` | app | conversation lifecycle |
| `verify.py` | `app/verify.py` | app | evidence engine |
| `antislop.py` | `app/antislop.py` | app | quality gate; direct workspace reads documented |
| — | `app/runner.py` | app | ExecutionRunner extracted from `server.py` |
| `store.py` | `infra/store.py` | infra | implements ProjectStore |
| `db.py` | `infra/db.py` | infra | schema v2 DDL + migrate |
| `strata.py` | `infra/strata.py` | infra | implements InferenceGateway |
| `execeng.py` | `infra/execeng.py` | infra | implements ExecutionBackend |
| `lockfile.py` | `infra/lockfile.py` | infra | implements AgentLock |
| `server.py` | `delivery/server.py` | delivery | handler, WS framing, broker, composition |
| `cli.py` | `delivery/cli.py` | delivery | CLI |
| `client.py` | `delivery/client.py` | delivery | API client |

## 6. Ports (domain/ports.py)

| Protocol | Implementer | Surface (summary of current call sites) |
|---|---|---|
| `ProjectStore` | `infra/store.py` + `db.py` | project/task/deps CRUD; state transitions with FSM legality; events append/query; checkpoint rows; counters and budgets; evidence rows; inference log; control-table rows |
| `InferenceGateway` | `infra/strata.py` | `health()`, `models()`, `chat(messages, options)` returning an `InferenceResult` with usage and timings; timeout and cooperative cancellation; `GatewayError`/`GatewayUnavailable`/`GatewayTimeout` classes |
| `ExecutionBackend` | `infra/execeng.py` | `run(command)` -> `CommandResult`; read/write file ops; git status/diff/log; workspace jail enforcement; command recording; `WorkspaceEscape` |
| `AgentLock` | `infra/lockfile.py` | atomic `acquire(task, role)`; `release`; stale-lock reclaim; heartbeat |

Protocols use `typing.Protocol` with `runtime_checkable` off; adapters satisfy
them structurally. Tests may substitute a fake (the existing test doubles for
Store and Strata already qualify).

## 7. Current violations — the migration backlog

`scripts/check_layers.py` run against the flat package (evidence:
`data/layer-check.txt`) reports 11 app -> infra violations:

| Module (app) | Illegal import | Replaces with |
|---|---|---|
| `agent.py` | `ape.execeng` | `ExecutionBackend` port |
| `agent.py` | `ape.strata` | `InferenceGateway` port |
| `orchestrator.py` | `ape.execeng` | `ExecutionBackend` port |
| `orchestrator.py` | `ape.lockfile` | `AgentLock` port |
| `orchestrator.py` | `ape.strata` | `InferenceGateway` port |
| `orchestrator.py` | `ape.store` | `ProjectStore` port |
| `intake.py` | `ape.execeng` | `ExecutionBackend` port |
| `intake.py` | `ape.store` | `ProjectStore` port |
| `control.py` | `ape.store` | `ProjectStore` port |
| `convlifecycle.py` | `ape.store` | `ProjectStore` port |
| `verify.py` | `ape.execeng` | `ExecutionBackend` port |

Delivery imports (`server.py`, `cli.py`, `client.py`) and infra imports are
legal today and stay legal. Domain imports are clean already.

## 8. Migration plan (single wave)

1. Create `ape/domain/`, `ape/app/`, `ape/infra/`, `ape/delivery/` with
   `__init__.py`; `git mv` each module to its target per section 5.
2. Add `domain/ports.py`; extract `ExecutionRunner` from `server.py` into
   `app/runner.py`.
3. Rewrite imports in one wave across `ape/`, `tests/`, `scripts/`:
   `from ape.store import Store` -> `from ape.infra.store import Store` for
   construction sites, and app-side uses switch to `ape.domain.ports` types.
4. Delete the old flat paths in the same wave. No compatibility shims
   (principle: migrate callers, then delete legacy APIs).
5. Verify: full `unittest` suite, `scripts/smoke_v21.py`, and
   `scripts/check_layers.py` exiting 0.

The checker classifies by module name plus directory, so it works against both
the flat layout (before) and the layered layout (after) without changes.

## 9. Enforcement

`scripts/check_layers.py` parses every `.py` under `ape/` with `ast`, resolves
each `ape.*` import to a module, and applies rules R1-R4 from section 3.

```
python scripts/check_layers.py            # check the repo's ape/ package
python scripts/check_layers.py --ape-dir DIR
```

Exit 0 clean; exit 1 with one line per violation (`file:line`, rule, layers).
Unclassified modules are reported so a new module cannot hide from the rules.
A future test may import the checker and assert zero violations as part of the
suite (optional; not required for the design).

Resolved 2026-12-28: `ape_import_targets` maps `ape.<layer>.<mod>` imports to the
module segment, and `from ape.<layer> import <mod>` resolves through
`node.names`, so the checker enforces the layered layout as written.
A future test may import the checker and assert zero violations as part of the
suite (optional; not required for the design).

Measured against the flat package on 2026-12-28: 11 violations, all app ->
infra (`data/layer-check.txt`).

## 10. What stays fixed

- REST + WS contract: `docs/api-contract.md`, `docs/rfc-v2.1.md` sections 4-5.
- Schema v2: `control` table, events-as-command-history (`docs/rfc-v2.1.md` §7).
- Control semantics: desired-state generations, last-write-wins, sample
  between tasks (`docs/rfc-v2.1.md` §6).
- Single-agent lock: LockFile atomic acquire + stale reclaim (ADR-004).
- Evidence gate: COMPLETED reachable only from VERIFYING (ADR-008).
- Anti-recursion defaults: depth 3, 100 tasks, 2 retries, 2 no-progress cycles.
- Stdlib-only package (ADR-002): the checker uses `ast` and `typing`, no pip.

## 11. Known limitations

1. `policy.py` reads config files from disk inside the domain layer (R1
   exception); the read happens once at startup, not per operation.
2. `antislop.py` reads workspace files directly (the quality gate is the only
   app use case that inspects the filesystem outside a port).
3. `cli.py` direct mode reaches adapters directly (v2.0 operator fallback);
   client mode goes through the API. Both remain.
4. The design changes organization, not behavior. Runtime proof is the existing
   82-test suite plus `smoke_v21.py` after the move, not a new test set.
