# ADR-010 — Local token auth on a loopback bind

Status: accepted (v2.1).

## Context

The Backend binds a listening socket. Mission §10: local-only by default,
loopback bind, no tunnel, no LAN exposure without authorization, and "the API
must not trust requests merely because they originate from the local machine."

Candidates:

1. Loopback bind only, no auth (trust local network boundary).
2. Loopback bind + persistent bearer token (`X-APE-Token`).
3. Full auth (OIDC/mTLS) — disproportionate for a single-user local service.

## Decision

Option 2. `secrets.token_hex(16)` generated at first serve, persisted at
`<data_dir>/server.token`, required on every `/api/*` request and the `/ws`
upgrade (`?token=` because browsers cannot set headers on the upgrade request).
`GET /api/health` is the only public route; static assets are public but
loopback-bound.

Rationale:

- A loopback bind alone still lets any local process (or any page in any
  browser the user runs, via DNS rebinding or fetch from a malicious local
  app) reach the API. The token makes the API reject unauthenticated callers
  even though the bind is loopback.
- The token never appears in event payloads or logs; clients read it from the
  data dir, `APE_TOKEN`, or `--api-token`.
- LAN exposure stays an explicit operator decision: `--host` on `ape serve`.

## Consequences

- Dashboard first visit prompts for the token (`ape token` prints it); stored
  in `localStorage`.
- CLI resolves the token from `APE_TOKEN` → `<data-dir>/server.token`.
- Rotating the token = deleting `server.token` and restarting the service.