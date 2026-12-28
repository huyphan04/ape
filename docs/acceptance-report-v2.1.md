# APE v2.1 — Acceptance Report (AC-01 .. AC-25)

Every acceptance criterion of the v2.1 mission mapped to code, tests, and
recorded evidence. The AC list is the mission brief (§12); each row was verified
against the code, the test suite (`data/test-run-v21-layered.txt`, **125 tests,
OK**), and the live drive recorded in `data/live-verify.txt` (2026-12-28).

The v2.0 report (`acceptance-report.md`) covers the v2.0 core criteria
(AC-01..AC-26 of that brief); this report maps the **v2.1 mission list** onto
the current layered tree (`ape/domain`, `ape/app`, `ape/infra`, `ape/delivery`).

## Suite overview

| Module | Covers |
|---|---|
| `tests/test_core_units.py` | DAG, FSM, lock, execution engine, action protocol, tool-call normalization |
| `tests/test_strata_adapter.py` | Strata adapter vs a fake in-process HTTP gateway |
| `tests/test_engines.py` | failure signature, retry budget, no-progress, quality gate, verification engine |
| `tests/test_orchestrator.py` | intake, happy path, error containment, conversation lifecycle |
| `tests/test_scenarios.py` | the 14 required failure scenarios |
| `tests/test_control.py` | control plane + orchestrator integration |
| `tests/test_server.py` | REST, auth, control, runner, WebSocket, CLI-over-API |

Suite evolution: 82 (v2.0 handoff) → 92 (mission tests) → 125 (v2.1 control
plane + backend service) → **148** (Wave 1–3 fixes, `edit_file`/line-range
`read_file`, Keep-Alive/fast cancel, unblock/detail/telemetry API). Full-suite
runs: `data/test-run-v21-base.txt` (5 pre-existing defects),
`data/test-run-v21-fix.txt` (125 OK after defect fixes),
`data/test-run-v21-layered.txt` (125 OK after the layered migration).

## Acceptance criteria

| AC | Criterion | Implementation | Test evidence | Live evidence |
|---|---|---|---|---|
| AC-01 | APE Backend runs independently | `ape/delivery/server.py` (`ApeServer`, runner thread, broker, static serving); `python -m ape serve` | `TestControlAndRunner.test_runner_is_server_owned`; `TestRest` (10 tests) | `ape status` → `service: ok version=2.1.0`; serve survives CLI/browser closure (live-verify §1) |
| AC-02 | Web Dashboard can create projects | `route_project_create` (POST /api/projects) + dashboard Projects page | `TestRest.test_create_project_via_api` (201 + intake rows) | live `project create` via API route (live-verify §1) |
| AC-03 | CLI can create projects | `ape project create` → `ApiClient.create_project` | `TestCliOverApi.test_cli_project_lifecycle` | live `P-169c16d067` created (live-verify §1) |
| AC-04 | Web and CLI share the same backend | no interface-specific route; both use `/api/*` + `/ws` | `docs/api-contract.md`; `TestRest` + `TestCliOverApi` against one server | live: dashboard fetch + CLI against 127.0.0.1:8420 (live-verify §6) |
| AC-05 | Both interfaces show consistent state | same `control` table, store, policies; command history via events | `test_conflicting_start_and_pause_two_clients`; `test_project_detail_and_subroutes` | live: `project list`/`status` identical across CLI and dashboard API (live-verify §1, §5) |
| AC-06 | Browser closure does not terminate execution | runner thread is server-owned; clients are request/response | `test_runner_is_server_owned` | live: execution continued across the kill/restart drive (live-verify §3) |
| AC-07 | Terminal closure does not terminate execution | same; CLI clients never hold execution state | `test_runner_is_server_owned` (fresh poller connection) | live-verify §3 |
| AC-08 | Backend restart recovers persisted projects | `_startup_recovery` scan in `serve()`; `Orchestrator.recover()`; `POST /recover` | `test_recover_endpoint`; scenario 10 | live: kill pid 2988 → restart → `startup recovery: re-armed P-169c16d067`; `lock_reclaimed` → `RECOVERING→RUNNING` → `recovered` (live-verify §3) |
| AC-09 | Strata is the exclusive inference gateway | `ape/infra/strata.py`; ADR-001; no cloud fallback | `TestStrataAdapter` (9 tests vs fake gateway) | live `doctor` + `inference health`: `qwen4-35b-a3b-ad-uncensored-iq2_xxs` loaded, 524288 context (live-verify §1) |
| AC-10 | Exactly one LLM agent executes at a time | `LockFile` atomic acquire; one runner thread; 409 on second start | `TestLock`; scenario 2; `test_second_project_start_conflict_409` | live lock: `{"pid": 2988, "task_id": "T-2818ac6ef9", "role": "architect"}` (live-verify §2) |
| AC-11 | Nested agents are prohibited | `KNOWN_ACTIONS` gate (no spawn/delegate actions); policy gate rejects unknown kinds | `TestActionProtocol`; scenario 2 | live: decompose/run/read_file/write_file/claim_complete only; no delegation events (live-verify §4) |
| AC-12 | DAG cycle detection works | `ape/domain/dag.py` (`find_cycle`, `validate_dag`, Kahn); dep-edge validation at decompose | `TestDag`; scenario 3 | live: `decompose_rejected` — dep edges from unknown task ids rejected (live-verify §4) |
| AC-13 | Retry budgets are enforced | `RetryBudget` (≤2 per signature, changed diagnosis required) | `TestRetryBudget`; scenario 6 | live: decompose rejection loop bounded by attempts + budget (live-verify §4) |
| AC-14 | No-progress detection works | `NoProgressTracker` (2 cycles → checkpoint + bounded recovery) | `TestNoProgressTracker`; scenarios 4–5 | pilot defect T-456a765f20 regression (fingerprint collapse, limitations 13) |
| AC-15 | Execution budgets are enforced | policy counters (`calls:task`, `calls:project`); per-task/project limits | scenario 7; `unblock.py` counter reset | live: `task_cycle_end outcome=budget "task model-call budget 12 exhausted"` → FAILED + budget checkpoint (live-verify §4) |
| AC-16 | Anti-slop checks work | `ape/app/antislop.py` quality_gate (deps, duplicates, secrets, TODO, fake tests, unrelated files) | `TestQualityGate`; scenario 12 | live: review evidence on pilot tasks; cli-verify quality gate ran at completion pipeline |
| AC-17 | Git and test evidence are collected | evidence rows (test_run/review/verification); git checkpoints; command recording | `TestVerificationEngine`; pilot evidence | live: pilot `verification_done` checks + `go test` exit 0; cli-verify test_run evidence (live-verify §1, §2) |
| AC-18 | Completion without evidence is rejected | FSM evidence gate; `verify.py` checks; ADR-008 | `TestVerificationEngine`; scenario 11 | live: pilot COMPLETED only after `verification evidence present and passing` (live-verify §1) |
| AC-19 | Pause, Resume, and Stop work correctly | control table desired-state + generations; idle-apply; task-boundary sampling | `test_pause_at_task_boundary`; `test_conflicting_start_and_pause_two_clients` | live: generations 2/3/4, `control_applied idle-apply`, command history (live-verify §5) |
| AC-20 | WebSocket reconnect restores current state | broker cursor in events table; `/events?after=`; hello/ping/pong frames | `test_ws_reconnect_catchup`; `test_ws_ping_pong`; `test_ws_stream_events` | live probe: hello frame + `\x8a\x09keepalive` pong (data/probe-ws.txt) |
| AC-21 | Local-only network restrictions verified | loopback bind `127.0.0.1`; ADR-010; Strata LAN note (limitations 1) | `test_static_dashboard_served_without_token`; auth tests | live: fetch on 127.0.0.1:8420; 401 without token (live-verify §6) |
| AC-22 | Workspace restrictions enforced | `ape/infra/execeng.py` jail (`resolve`, WorkspaceEscape); every file op traced | `TestExecutionEngine.test_jail`; scenario 13 | live: read_file/write_file events with resolved paths inside the workspace (live-verify §2) |
| AC-23 | Production deployment requires approval | `deploy_requires_approval` policy key (default true) | policy defaults; `TestCore` | install.md/startup docs; no deploy path without approval |
| AC-24 | End-to-end pilot passes automated tests | `pilot/` Go taskmaster (REST, SQLite, auth, tests, Docker Compose) | `go test ./...` (pilot evidence); APE suite | live: `P-3d469e4943 taskmaster [completed]` 8/8 tasks, 506 inference calls, `go test` exit 0 (live-verify §1) |
| AC-25 | Web and CLI control the same project without concurrent agents | single control table + runner lock; 409 second start; command history | `test_second_project_start_conflict_409`; `test_conflicting_start_and_pause_two_clients` | live: CLI control commands recorded with source/generation; one execution at a time (live-verify §5) |

## Verification method

- **Unit/scenario tests**: `python -m unittest discover -s tests` → **148/148 OK**
  (latest Wave 1–3 verification, 2026-12-28).
- **Layer enforcement**: `python scripts/check_layers.py` → exit 0, clean R1-R4.
- **Smoke**: `python scripts/smoke_v21.py` → **40 OK** (0 failures, 0 errors).
- **Browser check**: `python scripts/browser_check.py` → **11/11 PASS** (Chrome CDP).
- **Adapter tests**: fake in-process gateway; no gateway required.
- **Live drive** (2026-12-28): real Strata at `192.168.1.200:8080`, real serve on
  `127.0.0.1:8420` over the production data dir, CLI client mode, dashboard
  fetches, kill/restart recovery, control generations — all recorded in
  `data/live-verify.txt`.

## Known gaps (disclosed, not hidden)

- AC-14 no-progress: scenario-covered; the live drive exercised the retry/budget
  paths instead (the architect looped on decompose rejections, which the retry
  budget bounded).
- AC-24 pilot evidence was recorded at pilot completion (2026-12-27); the live
  drive re-confirmed the completed pilot through the API rather than re-running
  the Go build end-to-end.
- Dashboard rendered in a browser: **verified** (**11/11 PASS** via Chrome CDP
  on 2026-12-28 covering Token modal, controls, DAG view, Inspector drawer, and
  all 6 views; limitations 19).
- Strata binds the LAN interface (pre-existing infrastructure; APE does not
  widen it) — security.md §2.
- Context estimation is a `chars//4` heuristic, not the gateway tokenizer.