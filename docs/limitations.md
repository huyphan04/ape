# APE v2.1 — Known Limitations

Labeled honestly per mission §5.5. Anything unverified is marked **unverified**.

1. **Strata binds the LAN interface.** `127.0.0.1:8080` is refused; the adapter
   defaults to `http://192.168.1.200:8080`. Pre-existing Strata infrastructure.
   Operator fix: rebind Strata to loopback and set `APE_STRATA_URL`.
2. **Context estimation is rough.** `est_tokens = chars // 4` — a heuristic,
   not the gateway's tokenizer. It can only over- or under-estimate by a
   factor; the 5% headroom band absorbs normal variance. **Unverified** against
   real tokenizer counts at the boundary.
3. **Cancellation aborts sockets cooperatively.** `StrataAdapter` uses
   `http.client` Keep-Alive connections and `cancel()` sets a wake event and
   closes the active socket so the client unblocks quickly (`<0.5s` verified in
   `test_fast_cancel`). Strata itself may still finish generating the abandoned
   request on its single slot.
4. **DSH conversation creation from APE is not wired.** The host API exists
   (`sessionController.create/prompt`, verified live via cordis_inspect — see
   `dsh-conversation-findings.md`), but APE recovers from SQLite alone and does
   not call it. **Unverified** end-to-end from a non-DSH process; labeled, not
   claimed.
5. **pstack** is a DSH skill/workflow layer, not a binary APE integrates with
   (audit §4). Compatibility is stylistic.
6. **Retry diagnosis comparison is textual.** `RetryBudget.authorize` compares
   the new diagnosis string against the stored previous one; semantically
   identical but differently worded diagnoses count as changed. Bounded by the
   retry cap regardless.
7. **Anti-slop heuristics are syntactic.** Duplicate detection is exact
   8-line blocks; undeclared-dependency detection is import-vs-manifest
   matching. False positives are warnings (reviewable), not hard failures.
8. **Quality gate scope** is the changed-files set since the task's base
   commit; whole-repo auditing is the Verifier role's job, not the gate's.
9. **Windows path handling** uses `pathlib` throughout; POSIX hosts work but
   were not tested (only Windows was audited).
10. **Single orchestrator process by design.** The lock serializes execution,
    but two concurrent `ape run` processes on one data dir rely on the lock's
    stale-check race window (documented in `lockfile.py`). Sufficient for the
    single-agent constraint; not a cluster design.
11. **Reasoning-token budgeting**: prompts must budget `max_tokens` for
    `reasoning_content` (audit §2.3). The default 4096 can truncate long
    actions; operators raise it per project (pilot uses 8192).
12. **Git identity** for checkpoint commits: configured per-workspace by
    intake (`ape@local`); no global identity assumed.
13. **No-progress fingerprints refined (previously kind-coarse).**
    `action_fingerprint` now hashes a short `sha1` of the command for `run` and
    path (+ optional line span) for `read_file`, so alternating legitimate
    commands (e.g. `go build` → `go test`) no longer trip `no_progress`. To
    keep preventing read-only loops (pilot defect T-456a765f20),
    `NoProgressTracker` also tracks `read_only_streak` and stalls after
    `max(4, 2 * threshold)` consecutive cycles with unchanged `diff_hash` and
    `test_state`.

## v2.1 additions (Backend service)

14. **Broker pushes in-process; polls as fallback.** `EventBroker` wakes on a
    `threading.Condition` via `notify()` for immediate in-process push, with a
    `1.0 s` fallback poll for external CLI writers. Event ordering is by event
    id; durability lives in the `events` table (ADR-009).
15. **Pause/stop granularity is cycle boundaries.** `AgentRuntime.run_task()`
    checks `should_stop` at the start of each cycle, and `stop` calls
    `runner.interrupt()` (`StrataAdapter.cancel()`) to abort an in-flight
    inference socket. Control is also sampled between tasks.
16. **WebSocket read loop is minimal.** Client frames other than ping/close
    are ignored (the stream is server-to-client); fragmentation is not
    reassembled. Sufficient for the dashboard and tests; a full client
    implementation would need continuation handling.
17. **SQLite thread model.** One API connection shared by handler threads,
    serialized per request by `store_lock` (`git_view` now runs outside
    `store_lock`); runner and broker own separate connections
    (`check_same_thread=False`). File-level contention is handled by WAL +
    busy_timeout. Single-user local scale; not a cluster design.
18. **WS token in the query string.** Browsers cannot set headers on the
    upgrade request, so the token rides in `?token=`. It is not logged (handler
    logging is silenced), but any process with access to connection metadata
    could see it. Accepted for a loopback-bound local service.
19. **Dashboard browser render verified 2026-12-28.** `scripts/browser_check.py`
    drives headless Chrome over CDP (hand-rolled RFC 6455 client): token modal,
    control toolbar, DAG view toggle, Inspector drawer, and all six views
    visited. Result: **11/11 PASS** (Token modal, overview, projects, live,
    DAG view, Inspector drawer, code, monitor, settings, connection, project
    persistence).
20. **Metrics pages mark availability honestly.** System RAM, `ape.db` + WAL
    sizes, and context utilization (`last_prompt_tokens / max_context_tokens`)
    are now exposed via `/api/health` and `/api/telemetry` using stdlib.
    GPU/VRAM is still not exposed through the Backend API and remains marked
    "unavailable" instead of fabricated (mission: no fake metrics).