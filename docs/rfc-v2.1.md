# APE v2.1 — Backend Service RFC (delta over v2.0)

Status: accepted design. Scope: the v2.1 mission delta only. Everything the
v2.0 core already provides (orchestrator authority, agent runtime, Strata
adapter, execution engine, anti-recursion/slop engines, verification engine,
SQLite+Git state, CLI direct mode) is referenced, not restated. See
`docs/rfc.md`, `docs/architecture.md`, ADR-001..008.

## 1. Motivation and scope

v2.1 adds three things on top of the v2.0 core:

1. **APE Backend service** — an independent process (`python -m ape serve`)
   that owns the API, the execution runner, persistent state access, event
   publishing, and recovery. Browser or terminal closure must not stop a
   project. APE service termination must be recoverable from persistent state.
2. **Web Dashboard** — the primary interface (Overview, Projects, Live
   Execution, Code & Verification, System Monitoring, Settings & Policies),
   talking only to the Backend API.
3. **CLI-over-API** — the secondary interface. New `ape project ...`,
   `ape logs`, `ape inference`, `ape status`, `ape doctor` commands that go
   through the Backend REST API. The v2.0 direct commands remain as operator
   fallbacks and are documented as such.

Both interfaces hit the same API, read the same SQLite state, share the same
Orchestrator, the same single-agent lock, and the same execution policies.
Neither can bypass retry budgets or workspace restrictions.

## 2. Layer diagram

```mermaid
graph TB
    DASH[Web Dashboard<br/>static web/ + fetch + WebSocket]
    CLI2[CLI client mode<br/>ape project/logs/inference/status/doctor]

    subgraph BACKEND[APE Backend service — independent process]
        HTTP[REST + WebSocket endpoint<br/>ThreadingHTTPServer, loopback bind,<br/>X-APE-Token auth]
        RUNNER[Execution Runner<br/>one execution thread at a time]
        CTL[ControlPlane<br/>desired-state + command history]
        BROKER[Event Broker<br/>polls events table, broadcasts WS]
        STATIC[Static file server<br/>web/]
    end

    subgraph CORE[APE core — v2.0, unchanged authority]
        ORCH[Orchestrator<br/>scheduling, lock, budgets, retries,<br/>checkpoints, completion gate]
        RT[Sequential Agent Runtime]
        ENG[Execution Engine / Verification /<br/>Anti-Recursion / Anti-Slop]
        ADP[Strata Adapter]
        STRATA[(Strata gateway<br/>exclusive, local-only)]
    end

    DB[(SQLite ape.db<br/>+ control table, schema v2)]
    GIT[(Git workspace<br/>content checkpoints)]

    DASH --> HTTP
    CLI2 --> HTTP
    HTTP --> CTL
    HTTP --> RUNNER
    HTTP --> BROKER
    HTTP --> STATIC
    HTTP --> DB
    RUNNER --> ORCH
    CTL --> DB
    ORCH --> RT --> ADP --> STRATA
    ORCH --> ENG
    ORCH --> DB
    ENG --> GIT
    BROKER -. events .-> DB
```

Authority is unchanged: **Orchestrator > Runtime > Engines**. The Backend is a
delivery and lifecycle layer, not a second orchestrator. It never executes a
task itself; it starts, pauses, stops, resumes, and observes.

## 3. Backend boundaries

- The Backend owns: HTTP lifecycle, auth, the execution runner thread, control
  commands, event publishing, static dashboard serving, startup recovery scan.
- The Backend does not own: task semantics, scheduling, budgets, retries,
  completion. Those stay in the Orchestrator.
- Recovery: on service start, the runner scans persisted projects whose status
  implies interrupted execution (`active`, `running`, tasks in RUNNING /
  TESTING / REVIEWING / VERIFYING / RECOVERING) and re-arms them; the
  Orchestrator's existing `recover()` reclaims stale locks and resumes tasks
  from checkpoints. No new recovery mechanism.
- WebSocket is delivery only. Persistent truth is the `events` table plus the
  REST snapshot endpoints. A reconnecting client refetches a snapshot.

## 4. REST API contract

All routes are `/api/...` except `GET /api/health`. Auth: `X-APE-Token: <token>`
header (or `?token=` for the WebSocket upgrade). `GET /api/health` is the only
unauthenticated route; static assets are unauthenticated but loopback-bound.

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/health` | Service health; optional `?strata=1` probes the gateway |
| GET | `/api/projects` | List projects (id, name, status, workspace, counts) |
| POST | `/api/projects` | Create project: `{name, objective, workspace, requirements[], acceptance[]}` → intake |
| GET | `/api/projects/<id>` | Project detail: project row + task counts + usage + control state |
| GET | `/api/projects/<id>/tasks` | Task list with status, role, depth, deps |
| GET | `/api/projects/<id>/deps` | DAG edges `{task_id: [depends_on]}` |
| GET | `/api/projects/<id>/events` | Event log; `?task=`, `?limit=`, `?after=<event id>` |
| GET | `/api/projects/<id>/evidence` | Evidence rows (test_run / review / verification / acceptance) |
| GET | `/api/projects/<id>/checkpoints` | Checkpoint list |
| GET | `/api/projects/<id>/git` | `status`, `diff`, `log` via the Execution Engine inside the workspace jail; `?path=` selects view |
| GET | `/api/projects/<id>/inference` | Usage summary (calls, tokens) |
| GET | `/api/projects/<id>/policy` | Effective limits |
| PUT | `/api/projects/<id>/policy` | `{key: value}` set (validated against DEFAULTS keys) |
| POST | `/api/projects/<id>/control` | `{command: start|pause|resume|stop, reason}` |
| GET | `/api/projects/<id>/control` | Current desired state + generation |
| POST | `/api/projects/<id>/recover` | Run startup recovery for one project |
| GET | `/ws` | WebSocket event stream (`?token=`) |
| GET | `/` | Dashboard static files |

Error model: JSON `{error: string, detail?: string}` with meaningful status
codes — 400 validation, 401 missing/bad token, 404 unknown project/task,
409 conflicting control (e.g. second project start while one execution is
active), 422 intake failures. Command history: every control command is
recorded as an `event` of kind `command` (source, command, reason, generation)
so both interfaces can see who commanded what.

## 5. WebSocket event contract

- Handshake: `GET /ws?token=<token>` with `Upgrade: websocket`; server replies
  101. Token check happens at upgrade time (browsers cannot set headers).
- Frame payload: one JSON object per text frame:
  `{type, project_id, task_id?, kind?, payload, at, id?}`.
- Event types broadcast: every row appended to `events` (kind = the event kind
  the core already writes: `task_state`, `command`, `retry`, `blocked`,
  `testing_done`, `review_done`, `verification_done`, `gateway_error`, ...).
- Control frames: `{type: "ping"}` client→server keepalive; server sends
  `{type: "hello", ...}` on connect with broker cursor; `{type: "pong"}`.
- Reconnect semantics: client refetches `GET /api/projects/<id>?...` snapshot,
  then connects and streams deltas from the new cursor. `?after=` on `/events`
  is the catch-up path.

## 6. Control semantics (pause / resume / stop)

Persisted per project in the `control` table (`desired_state`, `generation`,
`reason`, `updated_at`). Desired states: `run`, `paused`, `stopped`, `idle`.

- **start** — set `desired=run`; runner spawns the Orchestrator loop for the
  project (single active execution; a second `start` on another project while
  one is active returns 409).
- **pause** — the loop stops scheduling new work and checkpoints the current
  operation: `add_checkpoint(pid, task, head_commit, "pause checkpoint")`,
  project status `paused`, desired reset to `idle`. The agent lock is released.
- **stop** — safe cancellation: the loop breaks between tasks, releases the
  lock, project status `stopped`. The in-flight task keeps its state (e.g.
  RUNNING) so resume can recover it; nothing is force-killed mid-operation.
- **resume** — set `desired=run`; the runner recovers (stale lock reclaim,
  interrupted-task resume via `RECOVERING → RUNNING`) and continues from the
  latest checkpoint.

Conflict rule: commands are last-write-wins on `desired_state` with a recorded
generation; the orchestrator samples control between tasks only, so a pause
arriving mid-inference applies at the next task boundary and both commands stay
visible in command history. Simultaneous `start`+`pause` from two interfaces
converge: the runner reads one desired state, applies it once, resets to idle.

The orchestrator loop samples `ControlPlane` between tasks (existing `run()`
structure): pause/stop break the loop; resume/start re-arm via the runner.
`max_tasks` and budgets are unaffected.

## 7. Data model delta (schema v2)

One new table; `SCHEMA_VERSION` 1 → 2.

```sql
CREATE TABLE IF NOT EXISTS control (
    project_id   TEXT PRIMARY KEY,
    desired_state TEXT NOT NULL DEFAULT 'idle',  -- idle|run|paused|stopped
    generation    INTEGER NOT NULL DEFAULT 0,
    reason        TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL
);
```

`events` (kind `command`) carries command history. No other schema change.

## 8. Strata adapter

Unchanged from v2.0 (`ape/strata.py`): health/models/chat, timeout and
cooperative cancellation, gateway error classes, usage logging. The Backend
exposes `?strata=1` on `/api/health` and `GET /api/inference/health` for the
dashboard's monitoring page. No cloud fallback anywhere.

## 9. Security model

- Loopback bind (`127.0.0.1`, configurable port) — no public endpoint, no
  tunnel, no LAN exposure without explicit authorization.
- Token auth: `data/server.token` generated at first serve (`secrets.token_hex`),
  readable by the operator; CLI reads it from the data dir or `--api-token`.
  The API does not trust a request merely because it is local.
- Workspace jail, destructive-command flags, command recording: unchanged from
  the Execution Engine (v2.0 AC-10/11/23).
- Deploy approval: unchanged (`deploy_requires_approval` policy key).
- Strata key stays out of logs and event payloads: unchanged.

## 10. Single-agent enforcement delta

Unchanged enforcement points: the LockFile (atomic acquire, stale reclaim), the
policy gate, one inference slot. New: the Backend allows **one active execution
thread** per service; `control start` on a second project while one execution is
active returns 409. Both interfaces funnel through the same control table, so a
start from either interface cannot create a concurrent agent.

## 11. CLI/API consistency rules

- Web and CLI read the same endpoints; no interface-specific route.
- Both share the control table, the policies, the orchestrator, the lock.
- Neither bypasses retry budgets: budgets live in the Orchestrator/Policy,
  below both interfaces.
- Conflicting operations resolve via `desired_state` generations + command
  history (recorded, visible to both).
- Verification: tests issue simultaneous status requests and conflicting
  control commands from two client objects against one server (AC-05, AC-25).

## 12. Test plan (mission §13 failure tests)

Mapped to new tests in `tests/test_server.py`, `tests/test_control.py`, plus
the existing suite:

1. second agent spawn attempt → LockFile + runner 409 (server test)
2. nested swarm execution → lock/scenario 2 (existing)
3. cyclic dependencies → scenario 3 (existing)
4. repeated failed command → no-progress scenarios (existing)
5. retry budget exhaustion → scenario 6 (existing)
6. no progress two cycles → scenarios 4–5 (existing)
7. execution budget exceeded → scenario 7 (existing)
8. Strata interrupted mid-inference → adapter timeout tests + gateway failure path
9. context exhaustion → agent context path (existing)
10. APE restart during a task → recovery scenarios 8–10 + backend restart test
11. browser closure during execution → runner thread is server-owned (test)
12. terminal closure during execution → same (test)
13. WebSocket reconnect → broker catch-up via `?after=` (test)
14. conflicting start/pause → control convergence test
15. completion without evidence → scenario 11 (existing)
16. unrelated files → scenario 12 (existing)
17. unauthorized filesystem access → scenario 13 + server path jail check
18. code regression → pilot verifier task (existing)

## 13. ADRs for this delta

- **ADR-009** — stdlib `http.server` service with an event-poll broker and
  hand-rolled RFC 6455 framing (no third-party dependencies; ADR-002 applies).
- **ADR-010** — local token auth on a loopback bind (no trusted-localhost
  assumption; token file + header, query param only for the WS upgrade).