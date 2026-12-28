# APE v2.1 — REST API and WebSocket Event Contract

Served by the APE Backend (`python -m ape serve`, default `127.0.0.1:8420`).
The Web Dashboard and the CLI use this contract exclusively; no interface has
a private route (rfc-v2.1 §4, §11).

## Authentication

- Header `X-APE-Token: <token>` on every `/api/*` request and the `/ws`
  upgrade. Token: `secrets.token_hex(16)`, persisted at `<data_dir>/server.token`
  at first serve; `ape token` prints it; `APE_TOKEN` env overrides for clients.
- The WebSocket upgrade carries `?token=<token>` (browsers cannot set headers).
- `GET /api/health` is the only unauthenticated route. Static dashboard assets
  are unauthenticated but loopback-bound.
- The API does not trust a request merely because it originates locally
  (ADR-010).

## Error model

JSON `{error, detail?}`. Status codes: 400 validation, 401 auth, 404 unknown
project/task/route, 409 conflicting control, 422 intake failure.

## Routes

| Method | Route | Notes |
|---|---|---|
| GET | `/api/health` | `{service, version, data_dir, execution_active, telemetry}`; `?strata=1` adds `strata` health probe. `telemetry` includes real stdlib RAM, DB/WAL bytes, `last_prompt_tokens`, `max_context_tokens` |
| GET | `/api/telemetry` | authenticated telemetry endpoint (same real stdlib RAM, DB/WAL bytes, context utilization fields) |
| GET | `/api/projects` | `projects[]` with per-project task counts (single aggregated query) |
| POST | `/api/projects` | `{name, objective, workspace, requirements[], acceptance[]}` → 201 + project row |
| GET | `/api/projects/<id>` | project + `task_counts` + `usage` + `control` + `last_checkpoint` + `active_execution` + `counters` + `last_prompt_tokens` |
| GET | `/api/projects/<id>/tasks` | tasks with `deps[]` (project-scoped `all_deps`) |
| GET | `/api/projects/<id>/tasks/<tid>` | `{task, deps, transitions, evidence, error_signatures, inference_calls}` (latest 20 inference calls) |
| POST | `/api/projects/<id>/tasks/<tid>/unblock` | reset `BLOCKED`/`FAILED` task to `READY`, clear task error signatures and `calls:task:<tid>` counter, emit `manual_unblock` |
| GET | `/api/projects/<id>/deps` | `{deps: {task_id: [depends_on]}}` (filtered by project) |
| GET | `/api/projects/<id>/events` | `?after=<event id>&limit=&task=`; SQL-filtered and bounded, returns `{events[], cursor}` |
| GET | `/api/projects/<id>/evidence` | evidence rows (test_run / review / verification, single project query) |
| GET | `/api/projects/<id>/checkpoints` | checkpoint rows |
| GET | `/api/projects/<id>/git` | `?view=status|diff|log|head` through the Execution Engine inside the workspace (runs outside `store_lock`) |
| GET | `/api/projects/<id>/inference` | `{calls, prompt_tokens, completion_tokens}` |
| GET | `/api/projects/<id>/policy` | effective limits (defaults merged with stored overrides) |
| PUT | `/api/projects/<id>/policy` | `{key: value}`; unknown key → 400; resolves project by id or name |
| POST | `/api/projects/<id>/control` | `{command: start|pause|resume|stop, reason?, source?}` |
| GET | `/api/projects/<id>/control` | `{desired_state, generation, reason, updated_at}` |
| POST | `/api/projects/<id>/recover` | `{recovered: [notes]}` |
| GET | `/ws` | WebSocket event stream (`?token=`) |
| GET | `/` | dashboard static files |

Project id resolution: exact id first, then name (same rule as the CLI).

## Control semantics

- `start` / `resume` — set `desired=run`; the runner spawns (or re-arms) the
  Orchestrator loop. A `start` on a second project while one execution is
  active returns 409.
- `pause` — sampled at **cycle boundaries** (and between tasks); checkpoints the current operation (`pause checkpoint`); project status `paused`; desired reset to `idle`.
- `stop` — sampled at cycle boundaries and triggers `runner.interrupt()` to abort any in-flight Strata socket immediately; the in-flight task keeps its state; project status `stopped`; desired reset to `idle`.
- When no execution is in flight, `pause`/`stop` apply immediately as a status
  change (recorded as `control_applied` with `source: idle-apply`).
- Every command is recorded as an `event` of kind `command` with source,
  reason, desired state, and generation. Conflicts are last-write-wins on
  `desired_state`; both commands stay visible in history.

## WebSocket contract

- Handshake: `GET /ws?token=<token>` with `Upgrade: websocket`; server replies
  101 with `Sec-WebSocket-Accept`. No token → 401 before upgrade.
- One JSON object per text frame. Event frames:
  `{type: "event", id, project_id, task_id, kind, payload, at}` — one per row
  appended to the `events` table.
- Control frames: server sends `{type: "hello", server_time, version}` on
  connect; client `ping` (opcode 9) is answered with `pong` (opcode 10);
  client `close` (opcode 8) is echoed. Client text/binary frames are ignored —
  the stream is server-to-client delivery.
- Reconnect: refetch `GET /api/projects/<id>` (or `/events?after=<cursor>`) and
  resume streaming. The broker uses `threading.Condition` + `notify()` for
  immediate in-process push with a `1.0 s` fallback poll for external CLI
  writers; the `events` table is the durable record, the socket is only
  delivery.

## Event kinds broadcast

Written by the core and the backend: `command`, `control_applied`, `task_state`,
`retry`, `blocked`, `manual_unblock`, `recovered`, `lock_reclaimed`, `testing_done`,
`review_done`, `verification_done`, `gateway_error`, `parse_error`, `no_progress`,
`action_rejected`, `run_finished`, plus execution-engine kinds (`command`,
`file_read`, `file_write` with optional `op: "edit"`, `git`, ...).

## Example session

```
GET  /api/health                      → 200 {"service":"ape","version":"2.1.0",...}
POST /api/projects                    → 201 {"id":"P-...","status":"intake",...}
POST /api/projects/P-.../control      → 200 {"command":"start","control":{...}}
GET  /ws?token=...                    → 101, then event frames as execution proceeds
GET  /api/projects/P-.../events?after=412 → catch-up after a disconnect
POST /api/projects/P-.../control      → 200 {"command":"pause",...}
GET  /api/projects/P-.../git?view=diff → diff through the workspace jail
```