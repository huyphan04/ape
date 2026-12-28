# ADR-011 — Layered Clean structure with ports and adapters

Status: accepted (v2.1 design phase); migration executed 2026-12-28 — checker
clean (exit 0), 125 tests green (`data/test-run-v21-layered.txt`).

## Context

The `ape/` package is flat: 22 modules sit side by side. Layers are implicit:
`server.py` mixes delivery, broker, and runner concerns; `agent.py` and
`orchestrator.py` import adapters (`ape.strata`, `ape.execeng`, `ape.store`,
`ape.lockfile`) directly; nothing enforces which layer a module belongs in.
v2.1 requires the same Orchestrator, lock, policies, and budgets under the Web
Dashboard and the CLI, which makes the layer boundaries an architectural
property rather than a convention.

Candidates:

1. Sub-packages `domain/`, `app/`, `infra/`, `delivery/` plus a `ports.py` of
   `typing.Protocol` classes, enforced by an `ast`-based checker script.
2. Protocol classes without sub-packages: types in one module, files stay flat.
   Boundaries stay implicit; the checker has nothing structural to check.
3. A dependency-injection framework wiring adapters into the orchestrator.
   Adds a runtime layer for no correctness gain at this scale.
4. An external import-linter tool. Violates ADR-002 (stdlib only).

## Decision

Option 1. See `docs/layered-structure.md` for the full blueprint: layer model,
dependency rules R1-R4, module mapping table, ports, and migration plan.

- `ape/domain/` — fsm, dag, antirecursion, roles, policy, ports. Pure rules;
  no I/O outside ports.
- `ape/app/` — orchestrator, agent, intake, control, convlifecycle, verify,
  antislop, runner. Use cases; depend on ports, not adapters.
- `ape/infra/` — store (+db), strata, execeng, lockfile. Adapters satisfying
  ports; may reuse domain types.
- `ape/delivery/` — server, cli, client. Transports; free to import anything.
- `ape/domain/ports.py` — `ProjectStore`, `InferenceGateway`, `ExecutionBackend`,
  `AgentLock` protocols. App code depends on the protocol; tests' existing fakes
  satisfy them structurally.

Enforcement: `scripts/check_layers.py` walks every `ape/*.py` with `ast`, maps
modules to layers, and applies R1-R4. Exit 1 lists each violation with rule and
layers. The script runs against both layouts, so it doubles as the migration
backlog: 11 app->infra violations exist today (agent, orchestrator, intake,
control, convlifecycle, verify importing store/strata/execeng/lockfile).

Consequences accepted:

- **Single-wave migration.** Modules move with `git mv`; every caller in
  `ape/`, `tests/`, `scripts/` is rewritten in the same wave; old flat paths are
  deleted. No compatibility shims.
- **Import churn.** ~60 import lines change across the package and tests. Pure
  text edits; behavior unchanged.
- **Policy and antislop exceptions.** `policy.py` reads config files inside the
  domain (limits load once at startup); `antislop.py` reads the workspace
  directly (the quality gate is documented as the exception).
- **Delivery direct mode.** `cli.py` may still drive the orchestrator directly
  (v2.0 operator fallback); client mode goes through the API.

## Rejected alternatives

- Option 2 (protocols, flat files): the boundary would live in comments, not in
  the tree. The checker could only verify module names, not direction.
- Option 3 (DI framework): a wiring layer at runtime for one process, one agent,
  local-only scale. The orchestrator already receives its collaborators as
  constructor arguments; ports formalize that, not replace it.
- Option 4 (import-linter): a pip dependency for what `ast` does in 80 lines.
