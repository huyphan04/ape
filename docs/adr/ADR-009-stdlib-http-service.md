# ADR-009 — Backend service on stdlib http.server with an event-poll broker

Status: accepted (v2.1).

## Context

v2.1 needs an independent Backend service: REST API, WebSocket event stream,
execution runner, static dashboard. ADR-002 fixed the package to Python stdlib
only (no pip). Candidates:

1. `http.server.ThreadingHTTPServer` + hand-rolled RFC 6455 framing + a broker
   thread polling the `events` table.
2. A third-party framework (FastAPI/Flask + uvicorn) — needs pip.
3. A custom asyncio server with `websockets` — needs pip.

## Decision

Option 1. The handler routes are table-driven; WebSocket framing is ~60 lines
(`encode_frame`/`decode_frame` in `ape/server.py`); the broker polls the events
table every 0.5 s and broadcasts new rows.

Consequences accepted:

- **Delivery, not storage.** WebSocket is a delivery mechanism; the `events`
  table plus REST snapshots are the truth. A reconnecting client refetches a
  snapshot and uses `?after=` for catch-up.
- **Thread model.** The API store connection is shared by handler threads and
  serialized with `store_lock` per request. The runner and broker own separate
  Store connections (`check_same_thread=False` in `db.connect`). SQLite WAL +
  `busy_timeout` handle file-level contention.
- **Cooperative pause/stop.** Control is sampled between tasks; a pause issued
  mid-inference applies at the next task boundary. Both commands stay in
  command history.
- **No compression, no per-message deflate** — not needed at local scale.

## Rejected alternatives

- Framework stack: violates ADR-002 for one dependency whose value is a
  routing table and a framing library.
- Push-based broker (event bus injected into Store): touches every write path
  for no correctness gain; polling the append-only table is simpler and the
  broker restarts cleanly from a cursor.