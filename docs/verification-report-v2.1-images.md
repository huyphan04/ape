# APE v2.1 — Re-verification Report with Image Evidence

Date: 2026-12-28 (Asia/Bangkok). Run: single-agent re-verification of the v2.1
mission features against real artifacts, with image evidence per surface.
Companion to `acceptance-report-v2.1.md` (the AC list) and
`.audit/ape-verify-images.tsv` (the decision trail).

## Predicate

A feature is verified when a real artifact shows it working: an exit code from
the actual run, a live HTTP/WS response, or an inspected screenshot of the
rendered surface. Text evidence and image evidence both count; carried-over
evidence from the 2026-12-28 live drive is labeled as carried.

## What ran

| Unit | Check | Result | Evidence |
|---|---|---|---|
| u1 | `python -m unittest discover -s tests` | 125 tests OK, exit 0 (151.5 s) | `data/test-run-reverify.txt` |
| u1 | `python scripts/check_layers.py` | exit 0, clean R1-R4 | `data/layer-reverify.txt` |
| u1 | `python scripts/smoke_v21.py` | 33 ran / 0 failures / 0 errors, exit 0 | `data/smoke-reverify.txt` |
| u2 | `GET /api/health`, `?strata=1` | 200; strata ok, model loaded, ctx 524288 | `data/reverify-serve.txt` |
| u2 | `GET /api/projects` no token / with token | 401 / 200 | `data/reverify-serve.txt` |
| u2 | static `/`, `/app.js`, `/style.css` | 200 html/js/css | `data/reverify-serve.txt` |
| u2 | WS probe (real ApeServer + fake gateway) | 101 upgrade, hello, pong, stream, control frames | `data/probe-ws.txt` |
| u3 | six CLI-over-API commands | status, doctor, list, status, logs, inference health | `data/reverify-cli.txt` |
| u3 | CLI image evidence | rendered terminal-style page, CDP screenshot | `data/evidence/cli-terminal.png` |
| u4 | dashboard render, 6 views | 7/7 PASS incl. WS connected | `data/browser-check.txt` |
| u4 | per-view screenshots | six PNGs inspected | `data/evidence/01..06-*.png` |

Serve was the process already listening on 127.0.0.1:8420 from the prior
session (reused, not restarted). Strata gateway `192.168.1.200:8080` was up.

## AC mapping

`This run` = evidenced by this re-verification. `Carried` = from the
2026-12-28 live drive or the test suite, not rerun here.

| AC | Criterion | This run | Carried | Evidence |
|---|---|---|---|---|
| AC-01 | Backend runs independently | health 200; `ape status`; overview card "Service ok (2.1.0)" | live-verify §1 | `01-overview.png`, `reverify-serve.txt`, `reverify-cli.txt` |
| AC-02 | Dashboard creates projects | new-project form rendered | TestRest create; live-verify §1 | `02-projects.png` |
| AC-03 | CLI creates projects | list shows both projects | live-verify §1 create P-169c16d067 | `cli-terminal.png` |
| AC-04 | Web and CLI share backend | CLI list == dashboard table | api-contract; TestRest+TestCliOverApi | `cli-terminal.png`, `01-overview.png` |
| AC-05 | Consistent state | identical project rows both interfaces | control tests | `01-overview.png`, `cli-terminal.png` |
| AC-06 | Browser closure keeps execution | — | test_runner_is_server_owned; live-verify §3 | tests |
| AC-07 | Terminal closure keeps execution | — | same (fresh poller) | tests |
| AC-08 | Restart recovers projects | serve pre-existing (no new kill) | live-verify §3 kill/restart | live-verify |
| AC-09 | Strata exclusive gateway | doctor + `?strata=1` + monitor gateway JSON | TestStrataAdapter | `05-monitor.png`, `cli-terminal.png` |
| AC-10 | One agent at a time | — | live lock live-verify §2; TestLock; scenario 2 | live-verify, tests |
| AC-11 | No nested agents | — | KNOWN_ACTIONS gate; scenario 2 | tests, live-verify §4 |
| AC-12 | DAG cycle detection | deps column rendered | TestDag; scenario 3 | `03-live.png`, tests |
| AC-13 | Retry budgets | — | TestRetryBudget; scenario 6 | tests, live-verify §4 |
| AC-14 | No-progress detection | event log row #2045 `no_progress` | scenarios 4-5 | `03-live.png`, tests |
| AC-15 | Execution budgets | policy rows incl. max_model_calls_per_task 80 | scenario 7 | `06-settings.png`, live-verify §4 |
| AC-16 | Anti-slop checks | review rows "0 errors, 0 warnings" | TestQualityGate; scenario 12 | `04-code.png`, tests |
| AC-17 | Git and test evidence | 24 evidence rows, 113 checkpoints; go test exit 0 | TestVerificationEngine | `04-code.png`, `cli-terminal.png` |
| AC-18 | Completion needs evidence | verification rows "evidence present and passing" | scenario 11; ADR-008 | `04-code.png`, live-verify §1 |
| AC-19 | Pause/resume/stop | control card "idle (gen 0)" | live-verify §5 generations | `03-live.png`, live-verify |
| AC-20 | WS reconnect | probe rerun; "connected" in every screenshot | test_ws_* | `probe-ws.txt`, `01..06-*.png` |
| AC-21 | Local-only network | 401 without token; health open | auth tests | `reverify-serve.txt` |
| AC-22 | Workspace jail | — | TestExecutionEngine.test_jail; scenario 13 | tests, live-verify §2 |
| AC-23 | Deploy needs approval | deploy_requires_approval true in policy table | policy defaults | `06-settings.png` |
| AC-24 | Pilot e2e tests | logs row `go test ./... exit_code 0` | pilot evidence (2026-12-27) | `cli-terminal.png`, pilot-evidence |
| AC-25 | CLI+web control one project | control card + command history | control tests | `03-live.png`, tests |

## Image evidence index

| File | Shows |
|---|---|
| `data/evidence/01-overview.png` | Overview: service ok 2.1.0, active execution none, data dir, projects table, WS connected |
| `data/evidence/02-projects.png` | Projects: new-project form + both projects with open buttons |
| `data/evidence/03-live.png` | Live Execution: 8 tasks with roles/deps, event log incl. no_progress row |
| `data/evidence/04-code.png` | Code & Verification: 24 evidence rows (test_run/review/verification), 113 checkpoints |
| `data/evidence/05-monitor.png` | System Monitoring: service/gateway ok, model, unavailable metrics honest, usage 506 calls |
| `data/evidence/06-settings.png` | Settings & Policies: 16 policy rows + set-policy form |
| `data/evidence/cli-terminal.png` | CLI-over-API: six commands and their outputs, rendered terminal-style |
| `data/evidence/cli-evidence.html` | Source page for the CLI screenshot |

## Capture findings (disclosed)

- **Display not compositing.** BitBlt of the full 1920x1080 virtual screen
  returned zero non-black pixels (`scripts/terminal_shot.py screen-full`), so
  screen capture is dead on this host (headless/remote session).
- **conhost PrintWindow garbles console glyphs.** PrintWindow into compatible
  DCs (flags 0/1/2, window DC and screen DC) rendered the console text as
  garbled glyphs while the title bar stayed correct; 32bpp stride and 96 DPI
  were ruled out via GetObjectW. The terminal window was therefore not usable
  as image evidence.
- **cua app consent.** `getApp` for cmd.exe needs a per-app consent prompt;
  approvals are disabled in this session, so it timed out. An optional retry
  path is granting that consent and letting cua capture the window, if cua's
  capture method survives the dead display.
- **Chosen fallback.** The CLI image evidence is the recorded command output
  rendered into a terminal-style HTML page (`scripts/cli_evidence.py`) and
  screenshotted in headless Chrome via CDP (`scripts/evidence_shot.py`). It is
  real pixels of the recorded output, labeled as rendered, not a window shot.
- **Git view "(empty)"** in `04-code.png`: the git view selector defaults to an
  empty selection for the selected project; evidence and checkpoint tables
  carry the substance.
- **cli-verify project** is `stopped` with 1 FAILED task: pre-existing state
  from the live-verify drive, not a new defect.

## Reproduce

```
python -m unittest discover -s tests          # 125 OK
python scripts/check_layers.py                # exit 0
python scripts/smoke_v21.py                   # 33 OK
python -m ape serve --port 8420                # backend on the data dir
python scripts/probe_ws.py                    # WS frames -> data/probe-ws.txt
python scripts/browser_check.py               # 7/7 + data/evidence/01..06.png
python scripts/cli_evidence.py                # data/evidence/cli-evidence.html
python scripts/evidence_shot.py file:///E:/job/ape/data/evidence/cli-evidence.html data/evidence/cli-terminal.png
```