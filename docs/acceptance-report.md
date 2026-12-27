# APE v2.0 — Acceptance Report (AC-01 .. AC-26)

Every acceptance criterion of the mission mapped to code, tests, and recorded
evidence. The AC list was reconstructed from the RFC (`rfc.md` §2–8), the ADRs
(ADR-001..008), and the test suite; each row was then verified against the code
and the actual test run (`data/test-run-10.txt`, **82 tests, OK**).

## Suite overview

| Module | Test classes | Covers |
|---|---|---|
| `tests/test_core_units.py` | TestDag, TestFsm, TestLock, TestExecutionEngine, TestActionProtocol, TestToolCallNormalization | DAG/FSM/lock/engine/protocol |
| `tests/test_strata_adapter.py` | TestStrataAdapter | 9 adapter tests vs a fake in-process HTTP server |
| `tests/test_engines.py` | TestFailureSignature, TestRetryBudget, TestNoProgressTracker, TestQualityGate, TestVerificationEngine | anti-recursion + anti-slop engines |
| `tests/test_orchestrator.py` | TestIntake, TestHappyPath, TestErrorContainment, TestConversationLifecycle | intake, full pipeline, lifecycle |
| `tests/test_scenarios.py` | TestScenario01..14 | the 14 required scenarios |

**Suite evolution at pilot completion**: 82 tests at handoff → **92 mission
tests** (`data/test-run-mission.txt`, OK) after the 5 fingerprint regression
tests and v2.1-era additions to the mission modules. The full suite
(`data/test-run-final.txt`) runs 125 tests: +38 from a parallel **APE v2.1
control-plane session** (trail `.audit/ape-v2.1.tsv`) that added a REST/WS
service, dashboard, and CLI-over-API on top of v2.0 — `test_control.py`
passes; `test_server.py` has 23 errors (a `BaseRequestHandler.__init__()`
signature bug in `ape/server.py`; that session's pwsh was ACL-blocked, so the
v2.1 tests were never run). Recorded in `docs/pilot-evidence.md` §9, not
silently fixed.

## Acceptance criteria

| AC | Criterion | Implementation | Test evidence |
|---|---|---|---|
| AC-01 | Project intake: objective + workspace, repo inspection, requirements, acceptance criteria, initial task graph | `ape/intake.py` (`create_project`, toolchain/test-command detection) | `TestIntake`; pilot init recorded 1 objective + 3 acceptance requirements |
| AC-02 | Persistent SQLite state (WAL); conversation never the source of truth | `ape/db.py`, `ape/store.py` (projects/tasks/deps/transitions/events/evidence/checkpoints/inference/errors/policy/counters/conversations) | `TestIntake`/`TestHappyPath` state assertions; recovery from `ape.db` alone (`docs/recovery.md`) |
| AC-03 | Task DAG with `depends_on`, cycles rejected (Kahn) | `ape/dag.py` (`find_cycle`, `validate_dag`, `topo_order`) | `TestDag`; scenario 3 (`TestScenario03CyclicDag`) |
| AC-04 | Task state machine; legal transitions; every transition persisted with reason | `ape/fsm.py`; `task_transitions` table | `TestFsm`; pilot `task_state` events (e.g. `PENDING→READY→RUNNING→…→COMPLETED`) |
| AC-05 | DAG validated at insertion and before execution | `ape/dag.py` (`validate_dag` called by orchestrator) | `TestDag`; orchestrator decomposition path |
| AC-06 | Single-agent lock: atomic acquire, stale reclaim, second acquire fails | `ape/lockfile.py` (`LockFile`, `LockHeldError`) | `TestLock`; scenario 2 (`TestScenario02NestedSwarm`); scenario 10 stale-lock reclaim |
| AC-07 | Strata adapter: health/models/chat, timeout+cancellation, explicit gateway errors, per-call usage logging | `ape/strata.py` (`GatewayUnavailable`/`GatewayTimeout`/`GatewayError`, `InferenceResult`) | `TestStrataAdapter` (9 tests vs fake HTTP server); `python -m ape doctor` against real gateway |
| AC-08 | Action protocol: one JSON action per reply; spawn/delegate/unknown actions rejected at the gate | `ape/agent.py` (`KNOWN_ACTIONS`, policy gate) | `TestActionProtocol.test_unknown_action_kept`; scenarios 1–2 |
| AC-09 | One runtime, six roles as instruction sets (never separate agents) | `ape/roles.py` (`system_prompt`, `build_user_context`) | `TestHappyPath` role coverage; pilot ran architect + developer roles in one runtime |
| AC-10 | Execution engine: shell/files/git inside a workspace jail; records command, cwd, exit, duration, changed files; bounded output | `ape/execeng.py` (`WorkspaceEscape`, `CommandResult`) | `TestExecutionEngine` (+ `test_jail`); scenario 13 (`TestScenario13UnauthorizedFilesystem`) |
| AC-11 | Destructive commands flagged and logged in events | `ape/execeng.py` destructive-pattern flag | `TestExecutionEngine.test_destructive_flagged`; `events` payloads |
| AC-12 | Budgets enforced: model calls per task/project, task/command duration, retries | `ape/policy.py`; counters table | scenarios 6–7 (`TestScenario06RetryExhaustion`, `TestScenario07TaskBudget`) |
| AC-13 | Retry budget ≤2 per failure signature; retry requires changed diagnosis; exhaustion → BLOCKED | `ape/antirecursion.py` (`RetryBudget`, `failure_signature`) | `TestRetryBudget`; scenario 6 |
| AC-14 | No-progress detector: two identical cycles → checkpoint, diagnose, one bounded recovery attempt | `ape/antirecursion.py` (`NoProgressTracker`) | `TestNoProgressTracker`; scenarios 4–5 |
| AC-15 | Decomposition depth ≤ 3, total tasks ≤ 100 | `ape/dag.py` (`max_reachable_depth`, caps in `validate_dag`) | `TestDag`; scenario 3 |
| AC-16 | Evidence-gated completion: a claim without matching evidence is rejected | `ape/verify.py` (checks incl. `executed_operations`, `test_evidence`) | `TestVerificationEngine`; scenario 11 (`TestScenario11FalseCompletion`) |
| AC-17 | Quality gate: undeclared deps, duplicates, hardcoded secrets, TODO/FIXME, fake/skipped tests, unrelated files | `ape/antislop.py` (`quality_gate`) | `TestQualityGate`; scenario 12 (`TestScenario12UnrelatedFiles`) |
| AC-18 | Traceability: every task maps to a requirement and an expected outcome | `requirements`/`tasks` tables; intake records requirements | `TestIntake`; pilot task rows carry `expected_outcome` |
| AC-19 | Scope control: writes outside declared scope flagged; architecture changes need an ADR note | `ape/antislop.py` scope checks | scenario 12 |
| AC-20 | Conversation lifecycle: handoff records persisted; recovery reconstructs context from state | `ape/convlifecycle.py`; `conversations` table; `ape handoff` | `TestConversationLifecycle` |
| AC-21 | COMPLETED requires ≥1 verification evidence row (evidence-gated transition) | `ape/fsm.py` + `ape/verify.py`; ADR-008 | scenario 11; pilot verifier task pipeline (`TESTING→REVIEWING→VERIFYING→COMPLETED`) |
| AC-22 | Recovery: crash mid-task resumes from checkpoint; gateway down handled explicitly; context exhaustion detected | orchestrator recovery paths; `docs/recovery.md` | scenarios 8–10 |
| AC-23 | Security: jail on every file op; APE opens no listener; outbound only to configured Strata; key never in logs; deploy needs approval | `ape/execeng.py`, `ape/policy.py`, `ape/strata.py`; `docs/security.md` | scenario 13; `TestExecutionEngine.test_jail`; code inspection (no key in event payloads) |
| AC-24 | DSH conversation API investigated live via the runtime; unverified parts labeled | `docs/dsh-conversation-findings.md`; ADR-007 | live `cordis_inspect` evidence (`sessionController.create/prompt/fork`, `agents.create/resume`) |
| AC-25 | 14 required scenarios green with the full suite | `tests/test_scenarios.py` (14 classes) | `data/test-run-10.txt`: 82 tests, OK |
| AC-26 | E2E pilot: Go task app driven by real Strata through APE; build + tests pass; evidence recorded | pilot project `taskmaster` (P-3d469e4943) in `E:\job\ape\pilot` | `docs/pilot-evidence.md` + `data/pilot-evidence-raw.md` (recorded at completion) |

## Verification method

- **Unit/scenario tests**: `python -m unittest discover -s tests` from
  `E:\job\ape` → 82 tests, OK (`data/test-run-10.txt`). Earlier runs:
  `data/test-run-1..9.txt` record the progression (73 green before the pilot
  defect fixes; +9 protocol/containment/normalization tests after).
- **Adapter tests**: no gateway needed — `tests/helpers.py` `FakeStrataServer`
  speaks the verified protocol in-process.
- **Pilot (AC-26)**: real Strata gateway at `http://192.168.1.200:8080`, real
  inference calls logged in `inference_calls`, real git checkpoints in the pilot
  repo, real `go build`/`go test` output recorded in `docs/pilot-evidence.md`.
- **Acceptance of each fix**: every pilot defect found in runs 1–5 got a
  regression test before the run was resumed (parser repair, error containment,
  tool-call normalization, final-gate runnable check).

## Known gaps (disclosed, not hidden)

- AC-24 is investigated-live but not wired end-to-end from a non-DSH process
  (labeled **unverified** in `docs/dsh-conversation-findings.md` and
  `docs/limitations.md` §4).
- Strata binds the LAN interface (pre-existing infrastructure; APE does not
  widen it) — `docs/security.md` §2.
- Context estimation is a `chars//4` heuristic, not the gateway tokenizer —
  `docs/limitations.md` §2.