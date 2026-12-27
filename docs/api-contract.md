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
| GET | `/api/health` | `{service, version, data_dir, execution_active}`; `?strata=1` adds `strata` health probe |
| GET | `/api/projects` | `projects[]` with per-project task counts |
| POST | `/api/projects` | `{name, objective, workspace, requirements[], acceptance[]}` → 201 + project row |
| GET | `/api/projects/<id>` | project + `task_counts` + `usage` + `control` + `last_checkpoint` + `active_execution` |
| GET | `/api/projects/<id>/tasks` | tasks with `deps[]` |
| GET | `/api/projects/<id>/deps` | `{deps: {task_id: [depends_on]}}` |
| GET | `/api/projects/<id>/events` | `?after=<event id>&limit=&task=`; returns `{events[], cursor}` |
| GET | `/api/projects/<id>/evidence` | evidence rows (test_run / review / verification) |
| GET | `/api/projects/<id>/checkpoints` | checkpoint rows |
| GET | `/api/projects/<id>/git` | `?view=status|diff|log|head` through the Execution Engine inside the workspace |
| GET | `/api/projects/<id>/inference` | `{calls, prompt_tokens, completion_tokens}` |
| GET | `/api/projects/<id>/policy` | effective limits (defaults merged with stored overrides) |
| PUT | `/api/projects/<id>/policy` | `{key: value}`; unknown key → 400 |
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
- `pause` — the loop stops scheduling and checkpoints the current operation
  (`pause checkpoint`); project status `paused`; desired reset to `idle`.
- `stop` — safe cancellation between tasks; the in-flight task keeps its state;
  project status `stopped`; desired reset to `idle`.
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
  resume streaming. The broker polls the events table every 0.5 s; the `events`
  table is the durable record, the socket is only delivery.

## Event kinds broadcast

Written by the core and the backend: `command`, `control_applied`, `task_state`,
`retry`, `blocked`, `recovered`, `lock_reclaimed`, `testing_done`, `review_done`,
`verification_done`, `gateway_error`, `parse_error`, `no_progress`,
`action_rejected`, `run_finished`, plus execution-engine kinds (`run`,
`read_file`, `write_file`, `git`, ...).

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