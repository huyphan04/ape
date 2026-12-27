# ADR-007 — Conversation lifecycle via persisted handoff records

Status: Accepted · 2026-12-27

## Context
APE runs inside/alongside DSH conversations that can be reset. Project identity
and working state must survive. The DSH conversation API needed investigation
before any claim (mission §3.8: do not invent APIs).

## Decision
- APE persists a `conversations` table: `{id, project_id, external_id, kind,
  started_at, last_seen_at, resume_payload}`. Handoff info (active task, role,
  last checkpoint, next action hint) is written there and in `events`.
- Recovery path: `ape status` / `ape resume` rebuild the working context purely
  from SQLite + git — no reliance on any conversation store.
- DSH-side integration: investigated via the runtime plugin API
  (`cordis_inspect` on the host). Findings recorded in
  `docs/dsh-conversation-findings.md`; capabilities that could not be proven
  from a live call are labeled **unverified** rather than claimed.

## Consequences
- Conversation changes are operationally irrelevant: same project id, same task
  graph, same checkpoints.
- If a future DSH API exposes conversation creation, APE records the returned id
  in `conversations.external_id` — additive, no schema change.
