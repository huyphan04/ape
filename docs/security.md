# APE v2.0 — Security Assessment

## 1. Permission scope

Full execution permission **inside the designated project workspace** only:

- Every file operation resolves through `ExecutionEngine.resolve()` — a
  resolved-path containment check against the workspace root. Escape raises
  `WorkspaceEscape` (scenario 13 proves it: an absolute path outside the
  workspace is rejected at the policy gate and never reaches disk).
- Commands run with `cwd` inside the workspace; cwd escapes are rejected.
- The APE data dir (`ape.db`, `agent.lock`, `config.json`) lives outside the
  project workspace and is not reachable through agent file actions.

## 2. Network exposure

| Surface | Binding | Evidence |
|---|---|---|
| Strata gateway | `192.168.1.200:8080` (LAN) | audit §2.2 — **pre-existing Strata infrastructure**, not chosen by APE |
| APE services | none — APE is a CLI/process, opens no listening ports | code: no server socket in the package |
| APE outbound | only the configured Strata base URL | `StrataAdapter` — single `_request` path; no other HTTP client exists |

APE does not widen Strata's exposure and configures no tunnel. Known gap
(disclosed, not hidden): Strata itself binds the LAN interface; loopback
connections to it are refused. Mitigation available to the operator: rebind
Strata to `127.0.0.1` in its launch profile and set `APE_STRATA_URL=
http://127.0.0.1:8080`. Until then, AC-23 holds for everything APE controls
(no APE listener; outbound deny-by-default by code inspection).

## 3. Authentication

- Strata API key: env `APE_STRATA_KEY` → config → key file fallback. Sent as
  `Authorization: Bearer` per request. Never logged: `inference_calls` stores
  tokens/latency/status only; events store command text and output tails.
- No credentials in the repository: `data/.gitignore` excludes the data dir;
  the key lives in `E:\strata_llm\api.txt` (outside both repos).

## 4. Destructive operations

- `DESTRUCTIVE_PATTERNS` (rm -rf, del /, rd /s, git reset --hard, git clean -f,
  git checkout --, Remove-Item -Recurse, mkfs, dd) flag commands; the flag and
  full command text are recorded in `events` (traceability, not prevention —
  the agent operates inside its authorized workspace).
- Every command records: command, cwd, exit code, duration, stdout/stderr
  tails, changed files, task id.

## 5. Agent authority boundaries

- The LLM proposes; the Orchestrator disposes: action vocabulary gate,
  workspace jail, command timeout cap, decomposition depth/task caps, retry
  budget, no-progress detector, model-call budgets.
- No spawn/delegate action exists in the protocol; unknown actions are rejected
  and recorded (scenarios 1–2).
- Single-agent lock: pid + heartbeat; only the Orchestrator acquires.

## 6. Production deployment

- `deploy_requires_approval=true` policy key; APE itself deploys nothing —
  deployment happens only if an agent runs deployment commands inside a
  project, which the event log records (`docker compose up -d` etc. appear as
  `command` events with their task id).
- Pilot scope: Dockerfile/compose are *deliverables* of the pilot repo; running
  them requires an explicit operator action.

## 7. Known residual risks (disclosed)

1. Strata binds LAN (§2) — operator-rebindable, pre-existing.
2. Shell commands run via `shell=True` inside the workspace — an agent could
   run arbitrary commands *as the user* within that constraint; bounded by
   event logging + workspace cwd, not by a seccomp-equivalent. Accepted risk
   for a local single-user executor.
3. `write_file` can overwrite any workspace file including tests — mitigated
   by the review gate (fake/skipped test scan) and the evidence-gated
   completion pipeline, not prevented.
4. Prompt-injection surface: project files are model-visible content. The
   protocol gate limits what a manipulated model can *do* (vocabulary, jail,
   budgets), which is the designed containment.

## 8. Verification map

| Control | Test |
|---|---|
| Workspace jail | `TestExecutionEngine.test_jail`, scenario 13 |
| Single-agent lock | `TestLock.*`, scenario 2 |
| Spawn/delegation prohibition | scenarios 1–2 |
| Destructive logging | `TestExecutionEngine.test_destructive_flagged` |
| Budget enforcement | scenarios 6–7 |
| Evidence-gated completion | `TestVerificationEngine.*`, scenarios 11–14 |
| Key never in logs | code inspection: no key in event payloads |