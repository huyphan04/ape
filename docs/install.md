# APE v2.1 — Installation and Startup Guide

## Requirements

| Requirement | Verified version |
|---|---|
| Python | 3.12+ (system install; **stdlib only — no pip packages**) |
| Git | 2.55+ |
| Strata gateway | terminal 0.1.93 / engine 0.1.94 (any llama.cpp-compatible server with `/health`, `/v1/models`, `/v1/chat/completions`) |
| OS | Windows (tested); POSIX works via the same code paths |

No installation step exists: APE is a pure-Python package with zero dependencies.

## Configuration

Three sources, in precedence order:

1. **Environment variables**
   - `APE_DATA_DIR` — APE data directory (default `E:\job\ape\data`).
     Holds `ape.db` (SQLite state) and `agent.lock` (single-agent lock).
   - `APE_STRATA_URL` — gateway base URL (default `http://192.168.1.200:8080`).
   - `APE_STRATA_KEY` — API key.
2. **Config file** `<APE_DATA_DIR>/config.json`:
   ```json
   {
     "strata_url": "http://192.168.1.200:8080",
     "strata_key_env": "APE_STRATA_KEY",
     "strata_key_file": "E:\\strata_llm\\api.txt"
   }
   ```
3. **Key file fallback**: if `APE_STRATA_KEY` is unset, the first `sk-strata-*`
   token found in `strata_key_file` is used.

## Startup — Backend service (v2.1, primary path)

```powershell
cd E:\job\ape

# 1. verify the gateway
python -m ape doctor

# 2. start the Backend service (independent process; survives client closure)
python -m ape serve --host 127.0.0.1 --port 8420
# prints the URL and the API token (persisted at data\server.token)

# 3. open the dashboard
#   http://127.0.0.1:8420/  — first visit asks for the token

# 4. create and drive a project through the API (CLI client mode)
python -m ape --api-url http://127.0.0.1:8420 project create `
  --name taskmaster --objective "<objective>" --workspace E:\job\ape\pilot
python -m ape --api-url http://127.0.0.1:8420 project start taskmaster
python -m ape --api-url http://127.0.0.1:8420 project status taskmaster
python -m ape --api-url http://127.0.0.1:8420 project pause taskmaster
python -m ape --api-url http://127.0.0.1:8420 project resume taskmaster
python -m ape --api-url http://127.0.0.1:8420 project stop taskmaster
python -m ape --api-url http://127.0.0.1:8420 logs taskmaster --limit 50
python -m ape --api-url http://127.0.0.1:8420 inference health
python -m ape --api-url http://127.0.0.1:8420 status
```

The config key `ape_server_url` (default `http://127.0.0.1:8420`) supplies the
default API URL; `--api-url` overrides it. The token resolves from `APE_TOKEN`
or `<data-dir>/server.token`.

## Startup — direct mode (v2.0 operator fallback)

```powershell
# 1. verify the gateway
python -m ape doctor

# 2. intake a project
python -m ape init --name taskmaster `
  --objective "<objective text>" `
  --workspace E:\job\ape\pilot

# 3. (optional) tune effective policy for the project
python -m ape policy taskmaster --set max_output_tokens=8192
python -m ape policy taskmaster --set max_model_calls_per_task=20

# 4. run the orchestrator (foreground or background)
python -m ape run taskmaster

# observe while running
python -m ape status taskmaster -v
python -m ape events taskmaster --limit 30
```

## CLI reference

### Backend API commands (client mode)

| Command | Purpose |
|---|---|
| `ape serve [--host H] [--port P]` | Run the Backend service (REST + WS + dashboard) |
| `ape token` | Print the Backend API token |
| `ape status` | Service health (no project argument) |
| `ape project create` | Intake a project through the API |
| `ape project list` | List projects with task counts |
| `ape project status <p>` | Project detail: tasks, control, usage, checkpoint |
| `ape project start/pause/resume/stop <p>` | Control commands through the API |
| `ape logs <p> [--task T] [--limit N] [--after ID]` | Event log through the API |
| `ape inference health` | Gateway health through the Backend |

### Direct commands (operator fallback)

| Command | Purpose |
|---|---|
| `ape init` | Project intake: record, requirements, acceptance criteria, initial task graph |
| `ape run <project>` | Orchestrator loop until no eligible tasks remain |
| `ape status <project> [-v]` | Project/task/lock/conversation state |
| `ape tasks <project>` | Task list with deps and states |
| `ape events <project> [--task T] [--limit N]` | Audit log |
| `ape policy <project> [--set K=V]` | Effective policy (persisted per project) |
| `ape recover <project>` | Startup recovery only (stale lock + interrupted tasks) |
| `ape doctor` | Strata health + model listing |
| `ape verify <project> [--command C]` | Project-level verification |
| `ape handoff <project>` | Persist conversation handoff record |

## Policy keys (defaults in `ape/domain/policy.py`)

`agent_concurrency=1`, `max_retries_per_signature=2`, `no_progress_threshold=2`,
`max_decomposition_depth=3`, `max_tasks_per_project=100`,
`concurrent_inference_requests=1`, `max_model_calls_per_task=12`,
`max_model_calls_per_project=400`, `max_task_duration_s=3600`,
`max_command_duration_s=900`, `max_context_tokens=524288`,
`max_output_tokens=4096`, `temperature=0.2`, `lock_stale_s=300`,
`lock_heartbeat_s=15`, `deploy_requires_approval=true`.

Effective values are snapshotted into the `policy` table at intake and editable
per project with `ape policy --set`.

## Tests

```powershell
cd E:\job\ape
python -m unittest discover -s tests -v
```

Tests: unit (DAG, FSM, lock, engine, adapter, anti-recursion, anti-slop,
verification), integration (intake, happy path, lifecycle), the 14 required
scenarios, the control plane, and the Backend service (REST, auth, control,
runner, WebSocket, CLI-over-API). The Strata adapter and server tests run
against a fake in-process HTTP server speaking the verified protocol — no
gateway required.

## Pilot (E2E)

```powershell
python -m ape init --name taskmaster --objective "<...>" --workspace E:\job\ape\pilot
python -m ape run taskmaster
```

See `docs/pilot-evidence.md` for the recorded run.
