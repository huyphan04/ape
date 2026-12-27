# ADR-002 — APE core in Python 3.12, stdlib only

Status: Accepted · 2026-12-27

## Context
System Python 3.12.10 is installed with **zero third-party packages** (pip list:
just pip). Node 24 exists but APE is a service/orchestrator, not a web app.
Candidates: Python stdlib, Python + pip deps, Node/TS.

## Decision
Python 3.12, stdlib only: `sqlite3` (state), `urllib.request` (Strata HTTP),
`unittest` (tests), `argparse` (CLI), `subprocess`/`threading` (execution),
`hashlib`/`json`/`pathlib`.

## Consequences
- No install step, no dependency drift, no supply chain — maximal anti-slop.
- HTTP client is hand-rolled but small (one POST + timeouts); cancellation via
  thread + timeout flag is sufficient for single-slot Strata.
- Tests run with `python -m unittest` — no pytest requirement.
