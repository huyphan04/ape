"""Shared test harness: fake Strata server, scripted agent, temp environments."""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
import sys
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ape.app.agent import Action  # noqa: E402
from ape.infra.execeng import ExecutionEngine  # noqa: E402
from ape.infra.lockfile import LockFile  # noqa: E402
from ape.app.orchestrator import Orchestrator  # noqa: E402
from ape.domain.policy import DEFAULTS, Policy  # noqa: E402
from ape.infra.store import Store  # noqa: E402
from ape.infra.strata import StrataAdapter  # noqa: E402


def git(args: str, cwd: Path) -> None:
    subprocess.run(["git"] + args.split(), cwd=str(cwd), check=True,
                   capture_output=True, text=True,
                   env={**__import__("os").environ,
                        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


class FakeStrataServer:
    """Real HTTP server speaking the verified Strata protocol.

    responses: queue of items consumed per /v1/chat/completions call:
      - dict  -> returned as the full JSON body
      - str   -> wrapped as assistant content
      - Action -> wrapped as assistant content (json.dumps of payload)
      - Exception-ish {"__error__": msg} -> HTTP 500
    health/models always served. `down` flag simulates gateway loss (server
    keeps running but /health fails) or use stop() for full loss.
    """

    def __init__(self):
        self.responses: list = []
        self.calls: list[dict] = []
        self.down = False
        self.latency_s = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code: int, obj) -> None:
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if outer.latency_s:
                    import time
                    time.sleep(outer.latency_s)
                if self.path == "/health":
                    if outer.down:
                        return self._send(200, {"status": "degraded", "loaded": False})
                    return self._send(200, {"status": "ok", "max_context": 524288,
                                            "model": "fake-model", "loaded": True,
                                            "service": "strata"})
                if self.path == "/v1/models":
                    return self._send(200, {"object": "list", "data": [{
                        "id": "fake-model", "object": "model",
                        "context_length": 524288}]})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.calls.append(payload)
                if outer.latency_s:
                    import time
                    time.sleep(outer.latency_s)
                if outer.down:
                    return self._send(503, {"error": {"message": "gateway down"}})
                if not outer.responses:
                    return self._send(200, {
                        "id": "x", "object": "chat.completion", "model": "fake-model",
                        "choices": [{"index": 0, "message": {
                            "role": "assistant",
                            "content": json.dumps({"action": "noop"})},
                            "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 2}})
                item = outer.responses.pop(0)
                if isinstance(item, dict) and "__error__" in item:
                    return self._send(500, {"error": {"message": item["__error__"]}})
                if isinstance(item, Action):
                    content = json.dumps(item.payload)
                elif isinstance(item, dict) and "choices" in item:
                    return self._send(200, item)
                elif isinstance(item, str):
                    content = item
                else:
                    content = json.dumps(item)
                return self._send(200, {
                    "id": "chatcmpl-fake", "object": "chat.completion",
                    "model": "fake-model",
                    "choices": [{"index": 0, "message": {
                        "role": "assistant", "content": content,
                        "reasoning_content": ""}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                              "total_tokens": 120}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.port = self.server.server_address[1]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "FakeStrataServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def queue(self, *items) -> "FakeStrataServer":
        self.responses.extend(items)
        return self


def make_env(tmp: Path, *, workspace_files: dict[str, str] | None = None,
             git_init: bool = True) -> dict:
    """Temp data dir + workspace (+ optional git repo + files)."""
    data_dir = tmp / "data"
    workspace = tmp / "workspace"
    data_dir.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    for name, content in (workspace_files or {}).items():
        p = workspace / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    if git_init:
        git("init -b main", workspace)
        git("config user.email t@t", workspace)
        git("config user.name t", workspace)
        if workspace_files:
            git("add -A", workspace)
            git('commit -m "initial"', workspace)
    store = Store(data_dir / "ape.db")
    return {"data_dir": data_dir, "workspace": workspace, "store": store}


def make_orchestrator(env: dict, server: FakeStrataServer | None = None,
                     **policy_overrides) -> Orchestrator:
    store: Store = env["store"]
    policy = Policy(store)
    url = server.url if server else "http://127.0.0.1:1"
    adapter = StrataAdapter(url, api_key="sk-test", timeout_s=30)
    for k, v in policy_overrides.items():
        policy.set_limit("seed", k, v)  # temp; real snapshot happens per project
    orch = Orchestrator(store, policy, adapter, env["data_dir"],
                        make_engine=ExecutionEngine, make_lock=LockFile)
    # apply overrides to every existing project
    for proj in store.list_projects():
        for k, v in policy_overrides.items():
            orch.policy.set_limit(proj["id"], k, v)
    orch._policy_overrides = policy_overrides
    return orch


def project_with_policy(orch: Orchestrator, name: str, objective: str,
                        workspace: Path, **overrides) -> dict:
    from ape.app.intake import create_project
    pid_seed = f"seed-{name}"
    limits = {**DEFAULTS, **overrides}
    project = create_project(orch.store, orch.policy, name, objective,
                              str(workspace), make_engine=ExecutionEngine)
    orch.policy.store.snapshot_policy(project["id"], limits)
    return project


def scripted(project: dict, *actions: dict) -> list:
    return [json.dumps(a) for a in actions]