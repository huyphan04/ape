# APE v2.0 — Pilot Evidence

The E2E pilot: project `taskmaster` (P-3d469e4943) driven to completion by APE
against the real Strata gateway. **Full record: `data/pilot-evidence-raw.md`**
(committed `68e0fda`) — this document is the curated summary; every claim here
is cited from the raw file, the run logs (`data/pilot-run-6..17.log`), or the
SQLite state (`ape.db`).

## 1. Setup

| Fact | Value |
|---|---|
| Project | `taskmaster`, id `P-3d469e4943`, workspace `E:\job\ape\pilot` (own git repo, gitignored in the outer repo) |
| Gateway | `http://192.168.1.200:8080`, model `qwen4-35b-a3b-ad-uncensored-iq2_xxs` (per recorded inference events), 1 slot, ~62 tok/s |
| Objective | Go task-management web app: net/http CRUD API, `modernc.org/sqlite` store, bearer auth, validation, httptest suite, Dockerfile/compose, README |
| Policy evolution | task budget 40→60→80; project budget 400→1000; `max_output_tokens=8192` |
| Runs | **17 total** — #1–#5 pre-handoff (root agent), #6–#17 pilot-driver subagent |
| Handoff state | T-456a765f20 (API) FAILED on budget 40; lock free; project blocked |

## 2. Final state

```
project: P-3d469e4943  taskmaster  [completed]
task counts: {'COMPLETED': 8}
inference: {'calls': 506, 'prompt_tokens': 1473634, 'completion_tokens': 161926}
```

| id | role | task | completed in |
|---|---|---|---|
| T-fc10e39f7c | architect | Analyze project and produce task decomposition | run #1 (pre-handoff) |
| T-d80c010dfb | developer | Scaffold Go module and SQLite task store | run #4 (pre-handoff) |
| T-456a765f20 | developer | Implement HTTP API: routing, bearer auth, validation, handlers | run #10 |
| T-2a60b20161 | developer | Wire application entrypoint and configuration | run #12 |
| T-43ea9239d2 | tester | Automated httptest suite for CRUD, auth and validation | run #14 |
| T-55106e6b3a | developer | Docker packaging: Dockerfile and docker-compose.yml | run #15 |
| T-64c58fc7cd | developer | README documenting the actual API | run #15 |
| T-771a0077b5 | verifier | Verify build, tests and README conformance | run #17 |

**Final gate** (raw §1): `orchestrator._final_gate` — all mandatory tasks
COMPLETED → project-level `go test ./...` ran once more (event #2143,
19:40:09 UTC, exit 0, 0.891 s) → PROJECT verification evidence row
(`passed=1`, 'project gate: `go test ./...` exit=0') → requirements marked met
→ project **completed**. 24 task-level evidence rows (test_run/review/
verification triples) + 1 PROJECT row, all `passed=1`.

## 3. Pilot tests (real evidence)

```
=== go build ./... ===   exit=0
=== go vet ./... ===     exit=0
=== go test ./... -count=1 ===
?   	taskmaster/cmd/taskmaster	[no test files]
ok   	taskmaster/internal/api	0.724s
?   	taskmaster/internal/task	[no test files]
```

16 test cases in `taskmaster/internal/api` (api_test.go), zero skips, zero
failures. Full output: `data/final-go-test.txt`.

## 4. Pilot files (13)

```
.gitignore 289 · ARCHITECTURE.md 5366 · CONFORMANCE.md 3964
docker-compose.yml 475 · Dockerfile 539 · go.mod 510 · go.sum 1710
README.md 3989 · cmd/taskmaster/main.go 2913
internal/api/api.go 8188 · internal/api/api_test.go 9526
internal/task/sqlite.go 8895 · internal/task/task.go 2419
```

No `$null` artifact remains (removed in `beda7b0`; later recreations ignored
via `.gitignore`, `5766115`).

## 5. Runs and defects (summary — raw §5 has the full log)

| Run | Outcome | Lever / fix |
|---|---|---|
| #1–#2 | tool_call markup parse errors (9 parse_error events) | normalization fix in `ape/agent.py` (`e540980`, handoff) |
| #3 | budget 40: read-only loop, zero writes | — |
| #4–#5 | further attempts/unblocks; handoff state | — |
| #6 | budget 60: same read loop; fingerprint gap diagnosed | — |
| #7 | budget 80 + fingerprint fix `7cd6c1b`; same loop | — |
| #8 | **detector fired** (6 cycles, stall checkpoint `a9b4f1c`); retry budget exhausted → BLOCKED | engine working as designed |
| #9 | DRIVER NOTE; model wrote api.go (`3f13356`) then overwrote it truncated | driver restore + io import (`beda7b0`) |
| #10 | **API COMPLETED** (`dbb43ab`); entrypoint loop → BLOCKED | — |
| #11 | entrypoint NOTE; stalled again | — |
| #12 | driver authored main.go + storeAdapter + smoke test (`74ce952`); **entrypoint COMPLETED** (`1fa5b68`); docker hit **project budget 400**; tester stalled | — |
| #13 | project budget 1000 + counter reset (`c8b31c5`); NOTEs; docker/tester → BLOCKED | — |
| #14 | driver authored api_test.go + validation + Dockerfile/compose (`9704936`); **tester COMPLETED** (`cd62e49`); docker/README stalled | — |
| #15 | driver authored README (`2def7bf`); **README COMPLETED** (`54e4b9b`); verifier stalled | — |
| #16 | verifier NOTE; ran vet/test exit 0 itself but stalled | — |
| #17 | driver authored CONFORMANCE.md (`26fde79`); **verifier COMPLETED** (`98ea8e7`); final gate → **completed** | — |

**9-defect index** (raw §5): (1) read-only loop — no-progress fingerprint
granularity; fixed `7cd6c1b` + limitations item 13. (2) tool_call markup parse
errors; fixed `e540980`. (3) api.go overwrite regression (run #9 attempt 2) —
model regression, not engine failure; restored from `3f13356`. (4) `$null`
artifact — cmd-semantics redirect file; `.gitignore` (`5766115`). (5) project-
budget counter class — `calls:project`; `unblock.py` extension (`c8b31c5`).
(6) missing request validation — `"status":""` on POST; `normalizeRequest` +
`ErrInvalidID`→400 (`9704936`). (7) malformed `<function={">` markup tail —
contained by the parser; recorded, not yet a normalization candidate. (8)
storeAdapter bridge — deliberate architecture (task.Store↔api.Store signature
mismatch). (9) model-observation-before-stall — docker/verifier ran build/vet/
test exit 0 but stalled without claiming; addressed by driver artifacts + NOTE
levers.

## 6. Inference totals

```
final:   506 calls / 1,473,634 prompt / 161,926 completion tokens
handoff: 172 calls /   516,814 prompt /  50,460 completion tokens
delta (runs #6–#17): 334 calls, +956,820 prompt, +111,466 completion
```

## 7. Key events

- **Verification evidence**: 25 rows, all passed — per-task test_run/review/
  verification triples (scaffold `go test ./...` 8.296 s; API 0.703 s;
  entrypoint 1.187 s; tester 2.86 s; docker 0.844 s; README 0.782 s; verifier
  0.828 s) + PROJECT gate.
- **Checkpoints**: 64 pilot git commits — 8 task-completion commits
  (`c65d897`, `194258d`, `dbb43ab`, `1fa5b68`, `cd62e49`, `19ca3b2`, `54e4b9b`,
  `98ea8e7`), 6 driver-fix commits, and ape stall/progress checkpoints
  (`a9b4f1c`, `3f13356`, `878ed83`, `705f8d2`, …).
- **Recoveries**: RECOVERING states across all task transition chains — retry
  authorized on changed diagnosis; retry budget 2/signature; bounded
  no-progress recovery attempts.
- **Claims (verbatim, truncated)**: API — "HTTP API layer implemented in
  internal/api/api.go per ARCHITECTURE.md section 3…"; tester — "Ran the
  automated httptest suite myself … 16 test cases … all PASS with zero skips";
  verifier — "Verification executed … with observed command output (not model
  claims): 1) `go build ./...` -> exit 0…".
- **Stall checkpoints on real runs**: `a9b4f1c` (run #8, 6-cycle stall) plus a
  stall checkpoint at every blocked task boundary.

## 8. Commit index

**Outer repo** (`E:\job\ape`): `7cd6c1b` antirecursion coarse fingerprints +
5 regression tests + limitations item 13 · `c8b31c5` unblock.py resets
`calls:project` · `68e0fda` raw evidence file (also swept the parallel v2.1
control-plane files — see §9). Pre-handoff: `e540980` tool-call parser,
`476e406` acceptance report.

**Pilot repo** (`E:\job\ape\pilot`): driver fixes `beda7b0` (api.go restore +
io import), `74ce952` (main.go + storeAdapter + smoke test), `5766115`
($null gitignore), `9704936` (api.go validation + api_test.go + Dockerfile/
compose), `2def7bf` (README), `26fde79` (CONFORMANCE.md); task completions
`c65d897`, `194258d`, `dbb43ab`, `1fa5b68`, `cd62e49`, `19ca3b2`, `54e4b9b`,
`98ea8e7`.

## 9. Suite state at completion (honest accounting)

- **Mission suite**: `data/test-run-mission.txt` — `Ran 92 tests … OK`
  (test_core_units, test_strata_adapter, test_engines, test_orchestrator,
  test_scenarios). 82 at handoff + 5 fingerprint regression tests + v2.1-era
  additions to the mission modules.
- **Full suite**: `data/test-run-final.txt` — `Ran 125 tests … errors=23`.
  The 23 errors are all `test_server.*`: a parallel **APE v2.1 control-plane
  session** (trail: `.audit/ape-v2.1.tsv`) added REST/WS service + dashboard +
  CLI-over-API on top of v2.0, wrote `tests/test_server.py`/`test_control.py`,
  and refreshed docs/code — but its pwsh was ACL-blocked, so the v2.1 tests were
  never run. Root cause of the 23 errors: `TypeError: BaseRequestHandler.__init__()
  got an unexpected keyword argument 'ape'` (handler signature bug in
  `ape/server.py`), with CLI-over-API tests then failing at `urlopen`. That is
  the v2.1 session's unfinished work — recorded here, not silently fixed.

## 10. Evidence artifacts in `data\`

`pilot-run-6.log` … `pilot-run-17.log` (run logs) · `final-go-test.txt` ·
`smoke-out.txt`/`smoke-err.txt`/`smoke-db.db` (run #12 binary smoke test) ·
`api-6304.go.txt` (api.go extracted from checkpoint `3f13356`) ·
`diag_events.py`/`diag_sharpen.py` (driver intervention scripts) ·
`pilot-test-out.txt` (run #14 test output) · `test-run-mission.txt` /
`test-run-final.txt` (suite runs).