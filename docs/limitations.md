# APE v2.0 — Known Limitations

Labeled honestly per mission §5.5. Anything unverified is marked **unverified**.

1. **Strata binds the LAN interface.** `127.0.0.1:8080` is refused; the adapter
   defaults to `http://192.168.1.200:8080`. Pre-existing Strata infrastructure.
   Operator fix: rebind Strata to loopback and set `APE_STRATA_URL`.
2. **Context estimation is rough.** `est_tokens = chars // 4` — a heuristic,
   not the gateway's tokenizer. It can only over- or under-estimate by a
   factor; the 5% headroom band absorbs normal variance. **Unverified** against
   real tokenizer counts at the boundary.
3. **Cancellation is cooperative.** A timed-out inference abandons the worker
   thread and raises `GatewayTimeout`; the underlying HTTP read is closed by
   socket timeout, not by an abort controller. Strata may finish generating the
   abandoned request. With 1 slot this rarely matters.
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
13. **No-progress fingerprints are kind-coarse.** `action_fingerprint` used to
    dump the whole action JSON, so `read_file`s of distinct paths produced
    distinct fingerprints and a read-only loop never stalled — the pilot API
    task burned 40/60/80-cycle budgets re-reading the same files. The fix
    collapses `read_file`/`run` to their kind (write_file/decompose keep a
    per-target digest). Residual trade-off: every `run` command shares one
    fingerprint, so alternating legitimate commands (go build → go test) can
    trip the bounded single recovery attempt; that is accepted, not silent.