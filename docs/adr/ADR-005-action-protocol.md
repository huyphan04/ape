# ADR-005 — JSON action protocol with orchestrator policy gate

Status: Accepted · 2026-12-27

## Context
The agent runtime must express arbitrary engineering work (shell, files, git,
decomposition, completion) through one agent, with the Orchestrator retaining
authority. Candidates: free-form tool-use loop, structured JSON actions, MCP-style
tool registry.

## Decision
Each inference reply must contain exactly one JSON action object (bare or in a
```json fence). Fixed vocabulary: `run`, `read_file`, `write_file`, `decompose`,
`claim_complete`, `block`, `noop`. The Orchestrator parses, validates against
policy (jail, budgets, depth, caps), then executes. Unknown actions are rejected
and recorded, never executed.

## Consequences
- The LLM can only *propose*; only the Orchestrator *permits*.
- Malformed/extra JSON = one no-progress cycle (bounded, not fatal).
- Simple to test: scripted agents in tests emit canned actions; the real agent
  emits the same protocol via Strata.
