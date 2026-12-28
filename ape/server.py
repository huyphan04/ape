"""APE Backend service (rfc-v2.1 §3-§5, §9-§10).

An independent process: REST + WebSocket API, one execution runner thread,
event broker, static dashboard serving, token auth on a loopback bind. The
runner owns the Orchestrator loop; the API never executes tasks itself.

Stdlib only (ADR-002, ADR-009): http.server + hand-rolled RFC 6455 framing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import struct
import threading
import time
import urllib.parse
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ape import __version__
from ape.control import ControlPlane
from ape.intake import create_project
from ape.orchestrator import Orchestrator
from ape.policy import DATA_DIR, Policy, load_config, strata_api_key
from ape.store import Store
from ape.strata import StrataAdapter

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TOKEN_FILE = "server.token"
STATIC_TYPES = {".html": "text/html", ".js": "text/javascript",
                ".css": "text/css", ".json": "application/json",
                ".svg": "image/svg+xml", ".png": "image/png",
                ".ico": "image/x-icon"}


# --------------------------------------------------------------- ws framing
def encode_frame(payload: bytes | str, opcode: int = 1) -> bytes:
    """Server->client frame (unmasked). opcode 1=text, 2=binary, 8=close,
    9=ping, 10=pong."""
    b = payload.encode("utf-8") if isinstance(payload, str) else payload
    n = len(b)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + b


def decode_frame(buf: bytes) -> tuple[dict | None, int]:
    """Parse one frame from `buf`. Returns (frame, consumed) or (None, 0) when
    the buffer does not yet hold a full frame. frame keys: opcode, payload,
    fin."""
    if len(buf) < 2:
        return None, 0
    b0, b1 = buf[0], buf[1]
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    offset = 2
    if length == 126:
        if len(buf) < offset + 2:
            return None, 0
        length = struct.unpack("!H", buf[offset:offset + 2])[0]
        offset += 2
    elif length == 127:
        if len(buf) < offset + 8:
            return None, 0
        length = struct.unpack("!Q", buf[offset:offset + 8])[0]
        offset += 8
    mask = b""
    if masked:
        if len(buf) < offset + 4:
            return None, 0
        mask = buf[offset:offset + 4]
        offset += 4
    if len(buf) < offset + length:
        return None, 0
    payload = buf[offset:offset + length]
    if masked:
        payload = bytes(p ^ mask[i % 4] for i, p in enumerate(payload))
    return {"opcode": opcode, "payload": payload, "fin": fin}, offset + length


class WsClient:
    """One connected WebSocket client (write-serialized)."""

    def __init__(self, wfile):
        self.wfile = wfile
        self.lock = threading.Lock()

    def send(self, obj) -> None:
        with self.lock:
            self.wfile.write(encode_frame(json.dumps(obj)))
            self.wfile.flush()

    def send_bytes(self, data: bytes) -> None:
        with self.lock:
            self.wfile.write(data)
            self.wfile.flush()


# ------------------------------------------------------------------- broker
class EventBroker:
    """Polls the events table and broadcasts new rows to WebSocket clients.

    WebSocket is delivery only: persistent truth is the events table plus the
    REST snapshot endpoints (rfc-v2.1 §5).
    """

    def __init__(self, db_path: Path | str, interval_s: float = 0.5):
        self.store = Store(db_path)  # own connection: polling runs off-thread
        self.interval_s = interval_s
        self._clients: list[WsClient] = []
        self._clients_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._last_id = self._max_id()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _max_id(self) -> int:
        row = self.store.conn.execute(
            "SELECT COALESCE(MAX(id),0) FROM events").fetchone()
        return int(row[0])

    def register(self, client: WsClient) -> None:
        with self._clients_lock:
            self._clients.append(client)

    def unregister(self, client: WsClient) -> None:
        with self._clients_lock:
            self._clients = [c for c in self._clients if c is not client]

    @property
    def clients(self) -> list[WsClient]:
        with self._clients_lock:
            return list(self._clients)

    def broadcast(self, obj: dict) -> None:
        for client in self.clients:
            try:
                client.send(obj)
            except OSError:
                self.unregister(client)

    def _loop(self) -> None:
        while not self._stop.is_set():
            with self._poll_lock:
                rows = self.store.conn.execute(
                    "SELECT * FROM events WHERE id > ? ORDER BY id LIMIT 500",
                    (self._last_id,)).fetchall()
                out = []
                for row in rows:
                    d = dict(row)
                    self._last_id = int(d["id"])
                    payload = d["payload"]
                    try:
                        payload = json.loads(payload)
                    except (json.JSONDecodeError, TypeError):
                        pass
                    out.append({"type": "event", "id": d["id"],
                                "project_id": d["project_id"],
                                "task_id": d["task_id"], "kind": d["kind"],
                                "payload": payload, "at": d["at"]})
            for obj in out:
                self.broadcast(obj)
            self._stop.wait(self.interval_s)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        with self._clients_lock:
            self._clients = []
        self.store.close()


# ------------------------------------------------------------------- runner
class RunnerBusy(Exception):
    def __init__(self, pid: str):
        super().__init__(f"execution already active for {pid}")
        self.pid = pid


class ExecutionRunner:
    """One execution thread at a time (rfc-v2.1 §10).

    The runner builds its own Store/Orchestrator connections (the API keeps a
    separate read connection), so a running project survives browser and
    terminal closure and the service can be restarted onto persisted state.
    """

    def __init__(self, server: "ApeServer"):
        self.server = server
        self._lock = threading.Lock()
        self._pid: str | None = None
        self._thread: threading.Thread | None = None
        self._result: dict | None = None
        self._orch: Orchestrator | None = None

    @property
    def active_pid(self) -> str | None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self._pid
            return None

    def start(self, pid: str) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                if self._pid == pid:
                    return  # already running this project
                raise RunnerBusy(self._pid or "")
        orch = self.server.build_orchestrator()
        thread = threading.Thread(target=self._run, args=(orch, pid),
                                   daemon=True)
        with self._lock:
            self._pid = pid
            self._thread = thread
            self._result = None
            self._orch = orch
        thread.start()

    def _run(self, orch: Orchestrator, pid: str) -> None:
        try:
            result = orch.run(pid)
        except Exception as exc:  # recorded in events by the orchestrator
            result = {"error": f"{type(exc).__name__}: {exc}"}
        with self._lock:
            self._result = result
        orch.store.add_event(pid, None, "run_finished", {
            "result": {k: v for k, v in result.items() if k != "recovery"}
            if isinstance(result, dict) else str(result)})

    def wait(self, timeout_s: float = 30.0) -> bool:
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=timeout_s)
        return not thread.is_alive()

    def shutdown(self, timeout_s: float = 5.0) -> None:
        with self._lock:
            thread = self._thread
        if thread and thread.is_alive():
            self.server.control.command(self._pid or "", "stop",
                                         source="service-shutdown")
            thread.join(timeout=timeout_s)

    def close(self) -> None:
        """Shutdown the execution thread and close its store connection."""
        with self._lock:
            thread = self._thread
            orch = self._orch
        if thread and thread.is_alive():
            pid = self._pid
            if pid:
                try:
                    self.server.control.command(pid, "stop",
                                                source="service-shutdown")
                except Exception:
                    pass
            thread.join(timeout=5.0)
        if orch is not None:
            try:
                orch.store.close()
            except Exception:
                pass


# ------------------------------------------------------------------- server
class ApeServer:
    def __init__(self, data_dir: Path | str = DATA_DIR, *,
                  host: str = "127.0.0.1", port: int = 0,
                  web_dir: Path | str | None = None,
                  strata_url: str | None = None, strata_key: str | None = None,
                  token: str | None = None, store: Store | None = None,
                  broker_interval_s: float = 0.5):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.port = port
        self.web_dir = Path(web_dir) if web_dir else Path(__file__).parent.parent / "web"
        self.store = store or Store(self.data_dir / "ape.db")
        self.store_lock = threading.RLock()
        self.control = ControlPlane(self.store)
        cfg = load_config()
        self.strata_url = strata_url or cfg["strata_url"]
        self.strata_key = strata_key if strata_key is not None else strata_api_key(cfg)
        self.token = token or self._load_token()
        self.runner = ExecutionRunner(self)
        self.broker = EventBroker(self.data_dir / "ape.db",
                                  interval_s=broker_interval_s)
        self._http: ThreadingHTTPServer | None = None

    # ---------------------------------------------------------------- token
    def _load_token(self) -> str:
        path = self.data_dir / TOKEN_FILE
        if path.exists():
            token = path.read_text(encoding="utf-8").strip()
            if token:
                return token
        token = secrets.token_hex(16)
        path.write_text(token, encoding="utf-8")
        return token

    def strata(self) -> StrataAdapter:
        return StrataAdapter(self.strata_url, api_key=self.strata_key)

    def build_orchestrator(self) -> Orchestrator:
        """Fresh connections for the runner thread (separate from the API
        store connection)."""
        store = Store(self.data_dir / "ape.db")
        policy = Policy(store)
        return Orchestrator(store, policy, self.strata(), self.data_dir,
                             control=ControlPlane(store))

    # -------------------------------------------------------------- serve
    def serve(self) -> None:
        self.broker.start()
        handler = partial(ApeHandler, ape=self)
        self._http = ThreadingHTTPServer((self.host, self.port), handler)
        self.port = self._http.server_address[1]
        thread = threading.Thread(target=self._http.serve_forever, daemon=True)
        thread.start()
        self._http_thread = thread

    def stop(self) -> None:
        if self._http:
            self._http.shutdown()
            self._http.server_close()
        self.broker.stop()
        self.runner.close()
        self.store.close()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    # ------------------------------------------------------------ git views
    def git_view(self, project: dict, view: str) -> dict:
        from ape.execeng import ExecutionEngine
        engine = ExecutionEngine(project["workspace"])  # no recorder: read-only
        if view == "status":
            return {"view": view, "status": engine.status_porcelain()}
        if view == "diff":
            result = engine.run("git diff", timeout_s=60)
            return {"view": view, "diff": result.stdout, "exit": result.exit_code}
        if view == "log":
            result = engine.run("git log --oneline -30", timeout_s=30)
            return {"view": view, "log": result.stdout, "exit": result.exit_code}
        if view == "head":
            return {"view": view, "head": engine.head_commit()}
        return {"view": view, "error": "unknown view"}


# ------------------------------------------------------------------ handler
class ApeHandler(BaseHTTPRequestHandler):
    ape: ApeServer  # bound via partial(ApeHandler, ape=server)

    def __init__(self, request, client_address, server, ape: "ApeServer"):
        self.ape = ape
        super().__init__(request, client_address, server)

    def log_message(self, fmt, *args):
        pass  # quiet: events table is the command/event record

    # ------------------------------------------------------------- plumbing
    def _parsed(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query)

    def _segments(self, path: str) -> list[str]:
        return [s for s in path.split("/") if s]

    def _send(self, code: int, body, *, content_type="application/json") -> None:
        if isinstance(body, str):
            data = body.encode("utf-8")
        elif isinstance(body, bytes):
            data = body
        else:
            data = json.dumps(body, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, code: int, obj) -> None:
        self._send(code, obj)

    def _error(self, code: int, error: str, detail: str = "") -> None:
        self._send_json(code, {"error": error, "detail": detail} if detail
                        else {"error": error})

    def _authorized(self) -> bool:
        header = self.headers.get("X-APE-Token", "")
        if header.strip() == self.ape.token:
            return True
        path, query = self._parsed()
        if path == "/ws":
            tokens = query.get("token", [])
            return bool(tokens) and tokens[0] == self.ape.token
        return False

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return {}

    # --------------------------------------------------------------- verbs
    # The API store connection is shared by handler threads; requests are
    # serialized with `store_lock`. The runner and broker own separate
    # connections, and the WebSocket read loop runs outside the lock.
    def do_GET(self):
        path, query = self._parsed()
        if path == "/api/health":
            return self.route_health(query)
        if path == "/" or (path and not path.startswith("/api/")
                            and not path.startswith("/ws")):
            return self.route_static(path)
        if not self._authorized():
            return self._error(401, "missing or invalid X-APE-Token")
        if path == "/ws":
            return self.route_ws()
        with self.ape.store_lock:
            return self._dispatch_get(path, query)

    def _dispatch_get(self, path: str, query) -> None:
        if path == "/api/projects":
            return self.route_projects_list()
        segs = self._segments(path)
        if segs and segs[0] == "api" and segs[1] == "projects":
            if len(segs) == 2:
                return self._error(404, "unknown project")
            pid = segs[2]
            project = self.ape.store.get_project(pid)
            if project is None:
                try:
                    project = self.ape.store.resolve_project(pid)
                except KeyError:
                    project = None
            if project is None:
                return self._error(404, f"project not found: {pid}")
            if len(segs) == 3:
                return self.route_project_detail(project)
            sub = segs[3]
            return self.route_project_sub(project, sub, query)
        return self._error(404, f"unknown route: {path}")

    def do_POST(self):
        path, _ = self._parsed()
        if not self._authorized():
            return self._error(401, "missing or invalid X-APE-Token")
        with self.ape.store_lock:
            return self._dispatch_post(path)

    def _dispatch_post(self, path: str) -> None:
        segs = self._segments(path)
        if segs == ["api", "projects"]:
            return self.route_project_create()
        if len(segs) >= 4 and segs[:2] == ["api", "projects"]:
            pid = segs[2]
            project = self.ape.store.get_project(pid)
            if project is None:
                try:
                    project = self.ape.store.resolve_project(pid)
                except KeyError:
                    project = None
            if project is None:
                return self._error(404, f"project not found: {pid}")
            sub = segs[3]
            body = self._read_body()
            if sub == "control":
                return self.route_control(project, body)
            if sub == "recover":
                return self.route_recover(project)
            return self._error(404, f"unknown sub-route: {sub}")
        return self._error(404, f"unknown route: {path}")

    def do_PUT(self):
        path, _ = self._parsed()
        if not self._authorized():
            return self._error(401, "missing or invalid X-APE-Token")
        with self.ape.store_lock:
            return self._dispatch_put(path)

    def _dispatch_put(self, path: str) -> None:
        segs = self._segments(path)
        if len(segs) == 4 and segs[:2] == ["api", "projects"] and segs[3] == "policy":
            project = self.ape.store.get_project(segs[2])
            if project is None:
                return self._error(404, f"project not found: {segs[2]}")
            return self.route_policy_put(project, self._read_body())
        return self._error(404, f"unknown route: {path}")

    # --------------------------------------------------------------- routes
    def route_health(self, query) -> None:
        out = {"service": "ape", "version": __version__,
               "data_dir": str(self.ape.data_dir),
               "execution_active": self.ape.runner.active_pid}
        if query.get("strata"):
            try:
                out["strata"] = self.ape.strata().health()
            except Exception as exc:
                out["strata"] = {"available": False, "error": str(exc)}
        self._send_json(200, out)

    def route_projects_list(self) -> None:
        counts = {}
        projects = []
        for p in self.ape.store.list_projects():
            tasks = self.ape.store.list_tasks(p["id"])
            by = {}
            for t in tasks:
                by[t["status"]] = by.get(t["status"], 0) + 1
            counts[p["id"]] = {"total": len(tasks), "by_status": by}
            projects.append({**p, "counts": counts[p["id"]]})
        self._send_json(200, {"projects": projects})

    def route_project_create(self) -> None:
        from ape.policy import DEFAULTS
        body = self._read_body()
        name = str(body.get("name", "")).strip()
        objective = str(body.get("objective", "")).strip()
        workspace = str(body.get("workspace", "")).strip()
        if not name or not objective or not workspace:
            return self._error(400, "name, objective and workspace are required")
        ws_path = Path(workspace)
        if not ws_path.is_dir():
            return self._error(400, f"workspace not a directory: {workspace}")
        try:
            project = create_project(self.ape.store, Policy(self.ape.store),
                                       name, objective, workspace,
                                       requirements=body.get("requirements") or None,
                                       acceptance=body.get("acceptance") or None)
        except Exception as exc:
            return self._error(422, "intake failed", str(exc))
        self._send_json(201, project)

    def route_project_detail(self, project: dict) -> None:
        pid = project["id"]
        tasks = self.ape.store.list_tasks(pid)
        by_status = {}
        for t in tasks:
            by_status[t["status"]] = by_status.get(t["status"], 0) + 1
        self._send_json(200, {
            "project": project,
            "task_counts": {"total": len(tasks), "by_status": by_status},
            "usage": self.ape.store.inference_usage(pid),
            "control": self.ape.control.state(pid),
            "last_checkpoint": self.ape.store.last_checkpoint(pid),
            "active_execution": self.ape.runner.active_pid == pid,
        })

    def route_project_sub(self, project: dict, sub: str, query) -> None:
        pid = project["id"]
        if sub == "tasks":
            tasks = []
            for t in self.ape.store.list_tasks(pid):
                tasks.append({**t, "deps": self.ape.store.task_deps(t["id"])})
            return self._send_json(200, {"tasks": tasks})
        if sub == "deps":
            return self._send_json(200, {"deps": self.ape.store.all_deps(pid)})
        if sub == "events":
            after = int((query.get("after") or ["0"])[0])
            limit = int((query.get("limit") or ["50"])[0])
            task = (query.get("task") or [None])[0]
            events = []
            rows = self.ape.store.conn.execute(
                "SELECT * FROM events WHERE project_id=? AND id > ? ORDER BY id ASC",
                (pid, after)).fetchall()
            if task:
                rows = [r for r in rows if r["task_id"] == task]
            for r in rows[-limit:]:
                d = dict(r)
                try:
                    d["payload"] = json.loads(d["payload"])
                except (json.JSONDecodeError, TypeError):
                    pass
                events.append(d)
            return self._send_json(200, {"events": events, "cursor":
                                          events[-1]["id"] if events else after})
        if sub == "evidence":
            return self._send_json(200, {"evidence": [
                e for t in self.ape.store.list_tasks(pid)
                for e in self.ape.store.task_evidence(t["id"])]})
        if sub == "checkpoints":
            rows = [dict(r) for r in self.ape.store.conn.execute(
                "SELECT * FROM checkpoints WHERE project_id=? ORDER BY id", (pid,))]
            return self._send_json(200, {"checkpoints": rows})
        if sub == "git":
            view = (query.get("view") or ["status"])[0]
            return self._send_json(200, self.ape.git_view(project, view))
        if sub == "inference":
            return self._send_json(200, self.ape.store.inference_usage(pid))
        if sub == "policy":
            from ape.policy import DEFAULTS
            limits = {**DEFAULTS, **self.ape.store.get_policy(pid)}
            return self._send_json(200, {"policy": limits})
        if sub == "control":
            return self._send_json(200, self.ape.control.state(pid))
        return self._error(404, f"unknown sub-route: {sub}")

    def route_control(self, project: dict, body: dict) -> None:
        pid = project["id"]
        kind = str(body.get("command", "")).strip()
        reason = str(body.get("reason", ""))
        source = str(body.get("source", "api"))
        if kind not in ("start", "pause", "resume", "stop"):
            return self._error(400, f"unknown control command: {kind!r}")
        try:
            state = self.ape.control.command(pid, kind, source=source,
                                               reason=reason)
        except KeyError as exc:
            return self._error(400, str(exc).strip('"'))
        active = self.ape.runner.active_pid
        if kind in ("start", "resume"):
            if active and active != pid:
                return self._error(409, "another project execution is active",
                                    f"active={active} requested={pid}")
            try:
                self.ape.runner.start(pid)
            except RunnerBusy as exc:
                return self._error(409, "another project execution is active",
                                    str(exc))
        elif kind in ("pause", "stop"):
            if not active or active != pid:
                # nothing in flight: apply the command immediately (status only)
                self._apply_idle_control(project)
        return self._send_json(200, {"command": kind, "control": state,
                                      "active_execution": self.ape.runner.active_pid})

    def _apply_idle_control(self, project: dict) -> None:
        pid = project["id"]
        state = self.ape.control.state(pid)
        desired = state["desired_state"]
        if desired in ("paused", "stopped"):
            self.ape.store.set_project_status(
                pid, "paused" if desired == "paused" else "stopped")
            self.ape.store.add_event(pid, None, "control_applied", {
                "desired": desired, "reason": state["reason"],
                "generation": state["generation"], "source": "idle-apply"})
            self.ape.control.idle(pid, f"applied {desired}")

    def route_recover(self, project: dict) -> None:
        orch = self.ape.build_orchestrator()
        try:
            notes = orch.recover(project)
        finally:
            orch.store.close()
        self._send_json(200, {"recovered": notes})

    def route_policy_put(self, project: dict, body: dict) -> None:
        from ape.policy import DEFAULTS
        pid = project["id"]
        applied = {}
        for key, value in body.items():
            if key not in DEFAULTS:
                return self._error(400, f"unknown policy key: {key}")
            self.ape.store.set_policy(pid, key, json.dumps(value))
            applied[key] = value
        return self._send_json(200, {"applied": applied,
                                      "policy": self.ape.store.get_policy(pid)})

    def route_static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        target = (self.ape.web_dir / rel).resolve()
        web = self.ape.web_dir.resolve()
        if not str(target).startswith(str(web)) or not target.is_file():
            return self._error(404, f"unknown file: {rel}")
        ext = target.suffix.lower()
        ctype = STATIC_TYPES.get(ext, "application/octet-stream")
        self._send(200, target.read_bytes(), content_type=ctype)

    # ----------------------------------------------------------- websocket
    def route_ws(self) -> None:
        key = self.headers.get("Sec-WebSocket-Key", "")
        if not key:
            return self._error(400, "missing Sec-WebSocket-Key")
        accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("utf-8")).digest()).decode("ascii")
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        client = WsClient(self.wfile)
        self.ape.broker.register(client)
        try:
            client.send({"type": "hello", "server_time": time.time(),
                         "version": __version__})
            self._ws_read_loop(client)
        except (OSError, ValueError):
            pass
        finally:
            self.ape.broker.unregister(client)

    def _ws_read_loop(self, client: WsClient) -> None:
        buf = b""
        while True:
            # read1: one raw read, returns whatever is available. A blocking
            # read(4096) would wait for 4096 bytes and starve ping/close frames.
            chunk = self.rfile.read1(4096)
            if not chunk:
                break
            buf += chunk
            while True:
                frame, consumed = decode_frame(buf)
                if frame is None:
                    break
                buf = buf[consumed:]
                opcode = frame["opcode"]
                if opcode == 8:  # close
                    client.send_bytes(encode_frame(b"", opcode=8))
                    return
                if opcode == 9:  # ping
                    client.send_bytes(encode_frame(frame["payload"], opcode=10))
                elif opcode == 0:  # continuation
                    continue
                elif opcode in (1, 2):
                    pass  # client text/binary: ignored (delivery is server->client)

# note: ApeHandler instances carry `.ape` (bound via partial at serve time).
