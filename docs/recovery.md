# APE v2.1 — Recovery Instructions

## What survives what

| Failure | Survives via |
|---|---|
| Context/conversation reset | SQLite (`ape.db`) — all state |
| Harness restart | SQLite + git checkpoints |
| APE process crash | SQLite + git; stale lock reclaimed on next run |
| Backend service crash/restart | SQLite + git; `ape serve` re-arms on the next control command; runner connections are rebuilt per start |
| Browser closure mid-execution | Runner thread is server-owned; execution continues |
| Terminal closure mid-execution | Same — CLI clients are request/response only |
| Inference interrupted | Task stays RUNNING; next run resumes from checkpoint |
| Strata gateway down | Explicit `GatewayUnavailable`; bounded retries; BLOCKED with reason |

Conversation history is never the source of truth. Every resumable fact is a
row: tasks, transitions, events, evidence, checkpoints, inference calls, error
signatures, policy, counters, conversations, control desired-state.

## Backend recovery (v2.1)

1. **Restart the service**: `python -m ape serve`. The token persists in
   `data\server.token`; clients keep working without reconfiguration.
2. **Interrupted execution**: a project left `active` with tasks in
   RUNNING/TESTING/REVIEWING/VERIFYING/RECOVERING is recovered on the next
   `control start`/`resume` (the runner calls the existing `Orchestrator.recover()`:
   stale lock reclaim + RECOVERING → RUNNING). The REST `recover` endpoint runs
   it without starting execution:
   `POST /api/projects/<id>/recover`.
3. **Pending control state**: `control` rows persist desired-state commands.
   A `pause`/`stop` recorded while the service was down applies on the next
   `run()` sample; a `start`/`resume` re-arms the runner.
4. **WebSocket reconnect**: clients refetch a REST snapshot (`/api/projects/<id>`,
   `/events?after=<cursor>`) and reconnect; the broker cursor lives in the
   `events` table, not in the socket.

## Manual recovery procedure

### 1. Inspect

```powershell
python -m ape status taskmaster -v     # task states, lock, usage
python -m ape events taskmaster --limit 50
python -m ape tasks taskmaster
```

### 2. Stale agent lock

`<data_dir>/agent.lock` holds `{pid, host, task_id, role, heartbeat_at}`.
Automatic: any `ape run`/`ape recover` reclaims a lock whose pid is dead or
heartbeat is older than `lock_stale_s` (recorded as `lock_reclaimed` event).
Manual: delete `data\agent.lock` if the holder is gone and reclaim misbehaves.

### 3. Interrupted tasks

Tasks left in RUNNING/TESTING/REVIEWING/VERIFYING/RECOVERING are resumed
automatically at the start of `ape run` (scenario 10): RECOVERING → RUNNING
with a `recovered` event. Content resumes from the last git checkpoint
(`checkpoints` table references the commit SHA).

### 4. Blocked tasks

```powershell
python -m ape events taskmaster --task <T-id>   # why it blocked
```

Unblock: fix the cause, then set the task ready again:

```powershell
python -c "from ape.store import Store; s=Store(r'E:\job\ape\data\ape.db'); s.transition('<T-id>','READY','manual unblock')"
python -m ape run taskmaster
```

### 5. Full rollback

```powershell
cd E:\job\ape\pilot
git log --oneline          # ape checkpoint commits mark task boundaries
git checkout <sha>         # content rollback
```

Control state (tasks/events) is not rolled back by git; use `ape events` to
find the boundary. A full control-state reset is `ape init` into a fresh
data dir (`APE_DATA_DIR`).

### 6. Database integrity

```powershell
python -c "import sqlite3; c=sqlite3.connect(r'E:\job\ape\data\ape.db'); print(c.execute('PRAGMA integrity_check').fetchone())"
```

WAL mode; `ape.db-wal`/`ape.db-shm` may sit beside the database — they are part
of it.

## Verified recovery evidence

- Scenario 10 (`tests/test_scenarios.py`): APE restarts during an active task —
  stale lock reclaimed, task resumed, completed.
- Scenario 8: gateway down mid-flight — explicit failure, bounded retries,
  BLOCKED with recorded reason.
- Scenario 9: context exhaustion — detected before inference, BLOCKED +
  checkpoint.
- `TestConversationLifecycle`: handoff records + recovery from persisted state.
- `TestControlAndRunner.test_recover_endpoint` / `test_runner_is_server_owned`:
  backend recovery of an interrupted task and server-owned execution.
- `TestWebSocket.test_ws_reconnect_catchup`: REST cursor catch-up after a
  disconnect.