# DSH Conversation API — Investigation Findings (mission §3.8, ADR-007)

Investigated: 2026-12-27 against the **running** host (DSH desktop 0.3.0-rc.5) via
live Cordis service introspection (`cordis_inspect`, platform=host,
provider=Service). This is evidence from the running installation, not from
documentation claims. Raw directory output was captured in the session's
cordis_inspect spill file.

## Services that manage conversations (verified present)

| Service key | Relevant methods (verbatim signatures) |
|---|---|
| `sessionController` | `@Remote('create') create(request: SessionCreateRequest): Promise<SessionCreateValue>` · `@Remote('prompt') prompt(request: SessionPromptRequest, signal): Promise<SessionPromptValue>` · `@Remote('list')` · `@Remote('search')` · `@Remote('fork')` · `@Remote('rename')` · `@Remote('cancel')` · `@Remote state` · `@Remote events` · `@Remote follow` · `@Remote wait` |
| `agents` | `async create(options: CreateAgentOptions): Promise<AgentHandle>` · `async resume(options: ResumeAgentOptions): Promise<AgentHandle>` · `async createFromData(data: SessionData, ...)` · `get(id: SessionId)` · `list()` |
| `agentLoop` | `async create(id: SessionId, options: AgentOptions, meta): Promise<Agent>` |
| `sessionData` | `create(header, options?)` · `open(id, options)` (read/write variants) |
| `sessionPersistence` | durable append-only session storage via per-session handles |
| `sessionQuery` | session querying |
| `sessionAutoResume` | `watch(signal)` · `decide(decision)` |
| `workingDirectory` | `get(session)` · `set(agent, path, signal)` — per-session cwd |

## Conclusions

1. **Conversation create/resume/prompt exists and is real.** `sessionController`
   exposes Remote `create` and `prompt`; `agents` exposes `create`/`resume`
   returning `AgentHandle`. A DSH-side controller could create a conversation,
   prompt it, and fork/rename/cancel it.
2. **These are host-internal/Remote APIs**, consumed by the Web GUI over the
   host connection (`/api` channel, `connection.createSharedFetchHandler`).
   APE is a standalone Python process; calling them would require speaking the
   DSH Remote wire protocol.
3. **Verified vs unverified:**
   - VERIFIED: the API surface exists on the running host with the signatures
     above (live introspection).
   - VERIFIED: APE persists handoff records and recovers project context from
     SQLite + git alone (`ape handoff`, `ape status`, `ape recover`; tests
     `TestConversationLifecycle`, scenario 10).
   - NOT VERIFIED (labeled, not claimed): end-to-end conversation creation
     *driven by APE over HTTP* — no live call was made from a non-DSH process;
     the Remote wire schema was not exercised.
4. **Design consequence (ADR-007):** APE does not depend on any DSH conversation
   API. `conversations.external_id` is the additive hook: if a future DSH-side
   bridge creates/resumes conversations for a project, it records the returned
   `SessionId` there. Recovery never needs it.

## How to re-verify

```
cordis_inspect { platform: "host", provider: "Service", method: "listService",
                 input: { service: "sessionController" } }
```
returns the exact contract with type declarations.