# APE v2.0 — Implementation Log

Chronological engineering record. Every significant decision, defect, and fix.

## Phase 0 — Environment audit (2026-12-27, ~22:31–22:55)

- Workspace `E:\job\ape`: empty git repo. Audited before writing anything.
- Located Strata: `%APPDATA%\Strata` config, `E:\strata_llm` data, terminal
  0.1.93 + engine 0.1.94 running (`strata.exe`, `strata-vision.exe`).
- `strata status`: model `qwen4-35b-a3b-ad-uncensored-iq3_s` READY, 1 slot,
  512K context, RTX 3060 10.8/12 GiB.
- Probed the API: `127.0.0.1:8080` **refused** → server binds `192.168.1.200`
  only. `/health`, `/v1/models`, `/props` confirmed llama.cpp-compatible +
  OpenAI `/v1` surface.
- Real inference probe: `APE-STRATA-PROBE-OK` — 200 OK, 1.54 s, 30 completion
  tokens, 61.8 tok/s gen, 15.6 tok/s prompt, prompt caching active,
  `reasoning_content` present, draft tokens active. Second probe with
  `max_tokens:32` returned `finish_reason:"length"` with empty content —
  reasoning consumed the budget. Design consequence: budget max_tokens for
  reasoning; adapter exposes usage.
- DSH desktop 0.3.0-rc.5 (runtime.json). pstack: no binary anywhere — a DSH
  skill/workflow layer only; compatibility conclusion recorded.
- Toolchains: Git 2.55, Go 1.27.4 (smoke build OK, CGO off), Python 3.12.10
  (**stdlib only** — pip list: just pip), Node 24.22.1, Docker 29.10.2.
- Report: `docs/environment-audit.md`.

## Phase 1 — RFC + ADRs

- `docs/rfc.md`: three-layer authority (Orchestrator > Runtime > Engines),
  component boundaries, action protocol, anti-recursion/slop design, security.
- ADR-001 Strata exclusive gateway · 002 Python stdlib only · 003 SQLite+Git ·
  004 single-agent lock · 005 action protocol · 006 anti-recursion layers ·
  007 conversation lifecycle · 008 evidence-gated completion.

## Phase 2–6 — Implementation

Modules (stdlib only): `policy`, `db`, `store`, `dag`, `fsm`, `lockfile`,
`strata`, `execeng`, `roles`, `agent`, `antirecursion`, `antislop`, `verify`,
`intake`, `convlifecycle`, `orchestrator`, `cli`. ~3,400 lines.

Smoke: compileall clean; `parse_action` handles fenced JSON, bare JSON, and
keeps unknown actions for structural rejection.

## Test-driven defect history (real runs, real fixes)

Suite grew to 73 tests (unit + integration + 14 scenarios). Run history:

| Run | Result | Defects found → fix |
|---|---|---|
| 1 | 32 errors | `Store.add_task`: 16 params vs 17 columns (missing `started_at`); Windows temp cleanup: SQLite connections not closed in tearDowns |
| 2 | same | off-by-one: VALUES had 16 items for 17 columns (counted programmatically, not by eye) |
| 3 | 17 errors | `AgentRuntime.gate`: `pid, limits = project["id"], self.policy.limits(pid)` — pid used in its own initializer; test asserted `json.loads` on already-parsed policy value |
| 4 | 12F+3E | `failure_signature` received `Action` dataclass, called `.get` (×2 sites); `_decompose` resolved deps single-pass so a cycle A→B/B→A lost the B edge (→ two-pass create-then-edge); unknown-action rejection event lacked `reason`; pipeline-internal `git diff --stat` counted as agent operation (→ `internal=True` tagging, verify excludes internal); verification tests' recorder wrote to a list not the store |
| 5 | 4F | scenario 3: developer tasks claimed with zero ops → verification retry consumed sibling's response (→ tasks do real work in scenario); scenario 4 asserted on `str(result)` dict (→ assert `task_cycle_end` outcome); scenario 7: independent task needed a dep-free design + real op; scenario 11: declared failing test command stops pipeline at TESTING (→ assert test_run evidence rejection) |
| 6 | 1F | scenario 6 debug dump revealed: attempt 3 ended via cumulative **budget** branch (no BLOCKED event) → `_final_gate` now marks project BLOCKED when no runnable tasks remain; test asserts bounded retries == 2 |
| 7–9 | **73/73 OK** | — |

Notable design corrections found by testing (not by reading):

1. **Retry authorization order** — `record_failure` stored the diagnosis, then
   `authorize` compared the new diagnosis against it → always "unchanged".
   Fixed: authorize-then-record.
2. **Pipeline-internal operations** — the completion pipeline's own git
   commands were counted as agent-executed evidence, letting false completions
   pass on retry. Fixed with `internal` flag end-to-end.
3. **Resumed tasks skipped by scheduler** — `next_ready` only picks READY, so
   restart-recovered RUNNING tasks were never resumed. Fixed: run() resumes
   active tasks before normal scheduling.
4. **Decompose cycle blindness** — single-pass dependency resolution dropped
   forward references, hiding real cycles. Fixed: two-pass.

## Phase 7 — DSH conversation investigation

- `cordis_inspect` (live host): `sessionController` exposes Remote
  `create/prompt/list/search/fork/rename/cancel/state/events/follow/wait`;
  `agents` exposes `create/resume/createFromData`. Findings doc:
  `docs/dsh-conversation-findings.md`. APE recovery needs none of it
  (SQLite-only); `conversations.external_id` is the additive hook.

## Phase 8 — E2E pilot (taskmaster)

- Go module proxy verified reachable: `modernc.org/sqlite` downloaded + ran
  (`sqlite-driver-ok`) — pure-Go SQLite viable with CGO off.
- `python -m ape doctor` → real Strata health OK.
- Intake: project `P-3d469e4943`, workspace `E:\job\ape\pilot`, policy tuned
  (`max_output_tokens=8192`, `max_model_calls_per_task=20`).
- Run: architect inspected the environment (go version, CGO, modcache,
  GOPROXY), wrote ARCHITECTURE.md, decomposed into a 7-task DAG
  (scaffold → API → entrypoint → tests → docker → README → verifier).
  Two `tool_call`-format parse errors self-recovered via the protocol's
  parse-error feedback path.
- Evidence: `docs/pilot-evidence.md` (written at completion).

## Git checkpoints

- `49edb58` — APE v2.0 core + engines + tests (73 green).
- Pilot repo checkpoints: every productive cycle commits
  (`ape checkpoint: <task> [<id> cycle N]`).