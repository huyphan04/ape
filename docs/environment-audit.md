# APE v2.0 — Environment Audit (Phase 0)

Audited: 2026-12-27, Asia/Bangkok. Every value below was observed on this machine
(commands and outputs recorded in the implementation log), not taken from claims.

## 1. Hardware and OS

| Item | Observed value | Evidence |
|---|---|---|
| OS | Windows (win32, x64) | runtime.json platform field |
| GPU | NVIDIA GeForce RTX 3060, 12288 MiB | `nvidia-smi --query-gpu=name,memory.total` |
| GPU driver | 621.40 | `nvidia-smi` |
| GPU at audit time | 10.8/12.0 GiB used, 55 °C, 31 W | `strata status` hardware view |
| RAM | 64 GB (per target spec; strata engine resident ~26.8 GB working set) | `Get-Process` WorkingSet64 |
| Workspace | `E:\job\ape` — empty Git repo, branch `main`, no commits | `git status` |

## 2. Strata inference gateway

### 2.1 Installation

| Item | Observed value |
|---|---|
| Terminal/Control bundle | **0.1.93** (`BUNDLE.json`, `VERSION`; bundled Python 3.12.15) |
| Engine component | **0.1.94-windows-x86_64-cuda-cuda13** (`components\shapes\q4_lite\engine\`) |
| Terminal root | `C:\Users\huyquoc\AppData\Local\Strata\terminal\current` |
| Launchers | `bin\strata.cmd` (PATH), `bin\strata-direct.ps1` (scripting) |
| Config dir | `%APPDATA%\Strata` (`settings.json`, `launch-presets\`, `profiles\`) |
| Data dir | `E:\strata_llm` (`settings.json` → `data_dir`; contains `models\`, `packs\`, `api.txt`) |
| Running processes | `strata.exe` (pid 11636, engine), `strata-vision.exe` (pid 18540), server owner pid 9452 |
| Subcommands | serve, profile, doctor, components, models, launch, connect, status, monitor, logs, connection, config, runtime, ops, bench, tune, presets, … (`strata --help`) |

### 2.2 Active serving profile

From `%APPDATA%\Strata\launch-presets\ad-uncensored-iq3_s-512k.json` and `strata status`:

| Setting | Value |
|---|---|
| Model | `qwen4-35b-a3b-ad-uncensored-iq3_s` (preset label "AD-Uncensored-IQ3_S 512K") |
| Family | qwen4 (architecture: text + image input, text output) |
| Context | 524288 tokens (max_model_len = context_length = 524288; output limit 524280) |
| Slots / parallelism | `total_slots: 1`, preset `parallel: 1` |
| Listen | **192.168.1.200:8080** (LAN interface; `127.0.0.1:8080` refused — see §5) |
| Auth | API key required (`/health` reports `api_key: true`) |
| Defaults | temperature 0.8, top_p 0.95, top_k 20, n_predict −1 (`/props`) |
| Drafting | speculative decoding active (`timings.draft_n`/`draft_n_accepted` in responses) |
| Vision | on (`strata-vision.exe` running; `/health` `images: true`) |

### 2.3 API protocol — verified, not assumed

Strata serves a **llama.cpp-server-compatible HTTP API with OpenAI `/v1` surface**:

| Endpoint | Verified behavior |
|---|---|
| `GET /health` | `{"status":"ok","max_context":524288,"model":"qwen4-35b-a3b-ad-uncensored-iq3_s","loaded":true,"service":"strata"}` |
| `GET /v1/models` | OpenAI list; `limit.context=524288`, `limit.output=524280`, status `loaded` |
| `GET /props` | llama.cpp props: `total_slots`, `default_generation_settings`, chat template |
| `POST /v1/chat/completions` | OpenAI chat schema; assistant message carries `content` + `reasoning_content`; `usage` incl. `prompt_tokens_details.cached_tokens` and `completion_tokens_details.reasoning_tokens`; `timings` incl. prompt/predicted rates and draft-token stats |

**Actual inference test** (2026-12-27 22:53 local):

```
POST http://192.168.1.200:8080/v1/chat/completions
Authorization: Bearer sk-strata-…  (key in E:\strata_llm\api.txt)
{"model":"qwen4-35b-a3b-ad-uncensored-iq3_s","messages":[{"role":"user","content":"Reply with exactly: APE-STRATA-PROBE-OK"}],"max_tokens":64,"temperature":0,"stream":false}
```

Result (HTTP 200, 1.54 s wall):

```json
{"id":"chatcmpl-690ea292a8fc48938a927007","object":"chat.completion",
 "model":"qwen4-35b-a3b-ad-uncensored-iq3_s",
 "choices":[{"index":0,"message":{"role":"assistant","content":"APE-STRATA-PROBE-OK",
   "reasoning_content":"The user wants me to reply with exactly \"APE-STRATA-PROBE-OK\"."},
   "finish_reason":"stop"}],
 "usage":{"prompt_tokens":36,"completion_tokens":30,"total_tokens":66,
   "prompt_tokens_details":{"cached_tokens":32},
   "completion_tokens_details":{"reasoning_tokens":20}},
 "timings":{"prompt_n":4,"prompt_ms":256.7,"prompt_per_second":15.6,
   "predicted_n":30,"predicted_ms":485.4,"predicted_per_second":61.8,
   "draft_n":22,"draft_n_accepted":18}}
```

Measured throughput: **~61.8 tok/s generation, ~15.6 tok/s prompt processing**, prompt
caching active. A prior probe with `max_tokens:32` returned `finish_reason:"length"`
with the answer entirely inside `reasoning_content` — the adapter must budget for
reasoning tokens, not just answer tokens.

`strata status` telemetry at audit time: 6 completed requests, first-engine-token
latency 2.733 s, 0 in flight.

### 2.4 Client integration surface

`strata connect` lists vendor-tested clients (opencode, codex, claude-code, cline,
omp, pi, hermes, openclaw, deepseek-harness). All consume the same HTTP API above.
APE uses the HTTP API directly through its own adapter — no client middleware.

## 3. DeepSeek Harness (DSH)

| Item | Observed value | Evidence |
|---|---|---|
| Desktop app | **0.3.0-rc.5** | `%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\runtime.json` |
| Node (runtime) | 24.22.3 | runtime.json / versions.json |
| Bundled Python | 3.12.14 | runtime.json |
| pnpm (runtime) | 11.28.5 | versions.json |
| Profile | `desktop` (`%USERPROFILE%\.dsh\profiles\desktop`) | `DSH_PROFILE` |
| Web GUI | http://127.0.0.1:50382 | `DSH_WEB_URL` |
| Install root | `%LOCALAPPDATA%\Programs\DeepSeek Harness` | `DSH_INSTALL_DIR` |

## 4. pstack

No standalone `pstack` binary, service, or directory exists anywhere under
`%USERPROFILE%` (recursive search, depth 3). pstack is present as a **DSH skill
workflow layer** — the session skill catalog includes `setup-pstack` ("check pstack
setup for DeepSeek Harness single-agent mode"), `poteto-mode`, and `poteto-help`.

**Compatibility conclusion:** pstack is a working-style/workflow extension for DSH,
not a runtime APE integrates with. APE's single-agent constraint is enforced by APE
itself (lock file + orchestrator scheduling), so pstack compatibility is a style
concern, not a dependency. Recorded as verified-by-absence; no pstack API to call.

## 5. Toolchains

| Tool | Version | Path | Build check |
|---|---|---|---|
| Git | 2.55.0.windows.4 | `C:\Program Files\Git\cmd\git.exe` | repo ops work |
| Go | 1.27.4 windows/amd64 | `C:\Program Files\Go\bin\go.exe` | smoke build+run OK (`go-ok`), CGO_ENABLED=0 |
| Python (system) | 3.12.10 | `%LOCALAPPDATA%\Programs\Python\Python312` | sqlite3 3.49.1; **stdlib-only** (pip list: just pip) |
| Node (system) | 24.22.1 | `C:\Program Files\nodejs\node.exe` | — |
| Docker | 29.10.2 / Compose v5.8.1 | Docker Desktop | for pilot deliverable |

## 6. Findings that shape the design

1. **APE core language: Python 3.12, stdlib only.** System Python has zero third-party
   packages; `sqlite3`, `urllib.request`, `unittest`, `argparse` cover every APE need.
   Zero pip dependencies = maximal anti-slop posture and no install step.
2. **Strata binds to the LAN interface, not loopback.** `127.0.0.1:8080` is refused;
   `192.168.1.200:8080` serves. The adapter's base URL must be configurable
   (default `http://192.168.1.200:8080`). Security note: Strata's exposure is
   pre-existing infrastructure; APE's own services bind loopback. Documented in the
   security assessment (AC-23) — APE does not widen it.
3. **Reasoning tokens consume the output budget.** Adapter/agent prompts must budget
   `max_tokens` including `reasoning_content`; a too-small budget yields
   `finish_reason:"length"` with empty `content`.
4. **Context is huge (512K) but slot count is 1.** Concurrency 1 is a physical
   property of the running profile, matching APE's single-agent constraint.
5. **Prompt caching works** (`cached_tokens: 32`) — stable prompt prefixes (role
   instructions first) will hit cache; context assembly should keep a stable prefix.
6. **Go CGO is disabled** — the pilot's SQLite driver must be pure Go
   (`modernc.org/sqlite`) if the module proxy is reachable, else a stdlib-only fallback.
7. **API key location:** `E:\strata_llm\api.txt` (client secret + key). APE reads it
   from config/env, never hardcodes it.