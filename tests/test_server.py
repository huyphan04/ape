"""Backend service tests (v2.1): REST, auth, control, runner, WebSocket, CLI.

Covers mission §13 failure tests: second-agent spawn attempt (runner 409),
nested swarm (lock), Strata interruption via the fake gateway, restart
recovery, WebSocket reconnect, conflicting start/pause, unauthorized access.
"""

from __future__ import annotations

import base64
import json
import socket
import struct
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from helpers import FakeStrataServer, make_env

from ape.delivery import cli as apicli
from ape.delivery.client import ApiClient
from ape.app.control import ControlPlane
from ape.domain.fsm import TaskState
from ape.app.intake import create_project
from ape.domain.policy import DEFAULTS, Policy
from ape.delivery.server import ApeServer, decode_frame
from ape.infra.store import Store


def wait_for(fn, timeout: float = 20.0, interval: float = 0.15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    return fn()


class WsTestClient:
    """Minimal raw-socket WebSocket client for the tests."""

    def __init__(self, host: str, port: int, token: str, timeout: float = 5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(b"0123456789abcde").decode()
        self.sock.sendall((
            f"GET /ws?token={token} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        self.head, self.rest = buf.split(b"\r\n\r\n", 1)

    @property
    def upgraded(self) -> bool:
        return b"101" in self.head

    def collect(self, timeout: float = 3.0,
                until=None) -> list[dict]:
        """Read frames until `until(frame)` is truthy or the timeout hits."""
        self.sock.settimeout(timeout)
        buf = self.rest
        out = []
        deadline = time.time() + timeout
        while time.time() < deadline:
            frame, consumed = decode_frame(buf)
            if frame is not None:
                buf = buf[consumed:]
                out.append(frame)
                if until is not None and until(frame):
                    return out
                continue
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
        return out

    def send_frame(self, payload: bytes = b"", opcode: int = 1) -> None:
        n = len(payload)
        mask = bytes([0x01, 0x02, 0x03, 0x04])
        head = bytearray([0x80 | opcode, 0x80 | n])
        head += mask
        masked = bytes(p ^ mask[i % 4] for i, p in enumerate(payload))
        self.sock.sendall(bytes(head) + masked)

    def close(self) -> None:
        try:
            self.send_frame(b"", opcode=8)
        except OSError:
            pass
        self.sock.close()


class ServerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake = FakeStrataServer().start()
        env = make_env(self.tmp / "env",
                       workspace_files={"README.md": "# p\n", "main.py": "print(1)\n"})
        self.env = env
        self.store = env["store"]
        web = self.tmp / "web"
        web.mkdir()
        (web / "index.html").write_text("<html><body>dashboard</body></html>",
                                        encoding="utf-8")
        self.server = ApeServer(env["data_dir"], port=0,
                                strata_url=self.fake.url, web_dir=web)
        self.server.serve()
        self.client = ApiClient(self.server.url, token=self.server.token)

    def tearDown(self):
        self.server.stop()
        self.broker_conn_close = getattr(self.server.broker, "store", None)
        try:
            if self.broker_conn_close is not None:
                self.broker_conn_close.close()
        except Exception:
            pass
        self.store.close()
        self.fake.stop()
        self._tmp.cleanup()

    # ------------------------------------------------------------- helpers
    def get(self, path: str, token=None):
        token = self.server.token if token is None else token
        req = urllib.request.Request(self.server.url + path,
                                     headers={"X-APE-Token": token})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def post(self, path: str, body=None, token=None):
        token = self.server.token if token is None else token
        data = json.dumps(body or {}).encode()
        req = urllib.request.Request(self.server.url + path, data=data,
                                     headers={"X-APE-Token": token,
                                                "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def make_project(self, name: str = "demo") -> dict:
        policy = Policy(self.store)
        project = create_project(self.store, policy, name, f"{name} objective",
                                 str(self.env["workspace"]))
        policy.store.snapshot_policy(project["id"], {
            **DEFAULTS, "max_model_calls_per_task": 6})
        return project


class TestRest(ServerTestBase):
    def test_health_unauthenticated_and_strata_probe(self):
        status, payload = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["service"], "ape")
        self.assertIn("version", payload)
        status, payload = self.get("/api/health?strata=1")
        self.assertEqual(status, 200)
        self.assertEqual(payload["strata"]["status"], "ok")

    def test_auth_required(self):
        status, _ = self.get("/api/projects", token="")
        self.assertEqual(status, 401)
        status, _ = self.get("/api/projects", token="wrong-token")
        self.assertEqual(status, 401)
        status, payload = self.get("/api/projects")
        self.assertEqual(status, 200)
        self.assertIn("projects", payload)

    def test_create_project_via_api(self):
        status, payload = self.post("/api/projects", {
            "name": "api-created", "objective": "built through the API",
            "workspace": str(self.env["workspace"]),
            "repo_url": "https://github.com/example/api-created",
            "prompt": "Follow Clean Architecture.",
            "requirements": ["works"], "acceptance": ["tests pass"]})
        self.assertEqual(status, 201)
        self.assertTrue(payload["id"].startswith("P-"))
        self.assertEqual(payload["repo_url"], "https://github.com/example/api-created")
        self.assertEqual(payload["prompt"], "Follow Clean Architecture.")
        tasks = self.store.list_tasks(payload["id"])
        self.assertEqual(len(tasks), 1)
        reqs = self.store.list_requirements(payload["id"])
        kinds = [r["kind"] for r in reqs]
        self.assertIn("acceptance", kinds)

    def test_create_project_validation(self):
        status, _ = self.post("/api/projects", {"name": "x"})
        self.assertEqual(status, 400)
        status, _ = self.post("/api/projects", {
            "name": "x", "objective": "o", "workspace": "/no/such/dir"})
        self.assertEqual(status, 400)
        status, _ = self.post("/api/projects", {
            "name": "x", "objective": "o",
            "workspace": str(self.env["workspace"]),
            "repo_url": "ftp://invalid.example.com/repo"})
        self.assertEqual(status, 400)

    def test_project_detail_and_subroutes(self):
        project = self.make_project("detail")
        pid = project["id"]
        status, payload = self.get(f"/api/projects/{pid}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["project"]["id"], pid)
        self.assertEqual(payload["task_counts"]["total"], 1)
        self.assertIn("control", payload)
        self.assertIn("usage", payload)
        status, tasks = self.get(f"/api/projects/{pid}/tasks")
        self.assertEqual(status, 200)
        self.assertEqual(len(tasks["tasks"]), 1)
        self.assertIn("deps", tasks["tasks"][0])
        status, deps = self.get(f"/api/projects/{pid}/deps")
        self.assertEqual(status, 200)
        self.assertIsInstance(deps["deps"], dict)
        status, ev = self.get(f"/api/projects/{pid}/events?limit=100")
        self.assertEqual(status, 200)
        self.assertGreater(len(ev["events"]), 0)
        self.assertLessEqual(ev["cursor"], ev["events"][-1]["id"])
        status, ck = self.get(f"/api/projects/{pid}/checkpoints")
        self.assertEqual(status, 200)
        self.assertIn("checkpoints", ck)
        status, inf = self.get(f"/api/projects/{pid}/inference")
        self.assertEqual(status, 200)
        self.assertIn("calls", inf)
        status, ctrl = self.get(f"/api/projects/{pid}/control")
        self.assertEqual(status, 200)
        self.assertEqual(ctrl["desired_state"], "idle")

    def test_events_after_cursor(self):
        project = self.make_project("cursor")
        pid = project["id"]
        before = self.get(f"/api/projects/{pid}/events?limit=500")[1]
        cursor = before["cursor"] if before["events"] else 0
        self.store.add_event(pid, None, "probe_marker", {"note": "after-cursor"})
        after = self.get(f"/api/projects/{pid}/events?after={cursor}&limit=500")[1]
        kinds = [e["kind"] for e in after["events"]]
        self.assertIn("probe_marker", kinds)

    def test_git_views(self):
        project = self.make_project("gitviews")
        pid = project["id"]
        status, payload = self.get(f"/api/projects/{pid}/git?view=status")
        self.assertEqual(status, 200)
        self.assertIn("status", payload)
        status, payload = self.get(f"/api/projects/{pid}/git?view=log")
        self.assertEqual(status, 200)
        self.assertIn("log", payload)
        status, payload = self.get(f"/api/projects/{pid}/git?view=head")
        self.assertEqual(status, 200)
        self.assertIsNotNone(payload["head"])

    def test_policy_get_put(self):
        project = self.make_project("policytest")
        pid = project["id"]
        status, payload = self.get(f"/api/projects/{pid}/policy")
        self.assertEqual(status, 200)
        self.assertEqual(payload["policy"]["max_model_calls_per_task"], 6)
        req = urllib.request.Request(
            self.server.url + f"/api/projects/{pid}/policy",
            data=json.dumps({"no_such_key": 1}).encode(),
            headers={"X-APE-Token": self.server.token,
                     "Content-Type": "application/json"}, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                self.assertEqual(resp.status, 400)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)
        req = urllib.request.Request(
            self.server.url + f"/api/projects/{pid}/policy",
            data=json.dumps({"max_model_calls_per_task": 9}).encode(),
            headers={"X-APE-Token": self.server.token,
                     "Content-Type": "application/json"}, method="PUT")
        with urllib.request.urlopen(req, timeout=30) as resp:
            self.assertEqual(resp.status, 200)
        limits = self.store.get_policy(pid)
        self.assertEqual(limits["max_model_calls_per_task"], 9)

    def test_static_dashboard_served_without_token(self):
        req = urllib.request.Request(self.server.url + "/")
        with urllib.request.urlopen(req, timeout=30) as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode()
        self.assertIn("dashboard", body)
        self.assertEqual(resp.headers["Content-Type"], "text/html")

    def test_unknown_route(self):
        status, _ = self.get("/api/projects/P-nope/tasks")
        self.assertEqual(status, 404)

    def test_task_detail_endpoint(self):
        project = self.make_project("task-detail")
        pid = project["id"]
        task = self.store.list_tasks(pid)[0]
        tid = task["id"]
        self.store.add_evidence(pid, tid, "test_run", True, "ok")
        self.store.bump_error(pid, tid, "sig-1", "detail")
        self.store.log_inference(pid, tid, "developer", "m", 123, 45, 10, "ok")
        status, payload = self.get(f"/api/projects/{pid}/tasks/{tid}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["task"]["id"], tid)
        self.assertIn("deps", payload)
        self.assertIn("transitions", payload)
        self.assertEqual(len(payload["evidence"]), 1)
        self.assertEqual(len(payload["error_signatures"]), 1)
        self.assertEqual(len(payload["inference_calls"]), 1)
        status, _ = self.get(f"/api/projects/{pid}/tasks/T-does-not-exist")
        self.assertEqual(status, 404)

    def test_task_unblock_endpoint(self):
        project = self.make_project("unblock")
        pid = project["id"]
        task = self.store.list_tasks(pid)[0]
        tid = task["id"]
        self.store.transition(tid, TaskState.READY, "test setup")
        self.store.transition(tid, TaskState.RUNNING, "test run")
        self.store.transition(tid, TaskState.BLOCKED, "test block")
        status, payload = self.post(f"/api/projects/{pid}/tasks/{tid}/unblock", {})
        self.assertEqual(status, 200)
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["status"], TaskState.READY.value)
        self.assertTrue(payload["resumed"])
        self.server.runner.wait(timeout_s=10.0)

    def test_events_sql_filter_by_task_and_limit(self):
        project = self.make_project("ev-filter")
        pid = project["id"]
        t1 = self.store.list_tasks(pid)[0]
        t2 = self.store.add_task(pid, "t2", "developer", expected_outcome="ok")
        self.store.add_event(pid, t1["id"], "note", {"i": 1})
        self.store.add_event(pid, t2["id"], "note", {"i": 2})
        self.store.add_event(pid, t1["id"], "note", {"i": 3})
        status, payload = self.get(
            f"/api/projects/{pid}/events?task={t1['id']}&limit=100")
        self.assertEqual(status, 200)
        self.assertTrue(all(e["task_id"] == t1["id"] for e in payload["events"]))
        notes = [e["payload"]["i"] for e in payload["events"] if e["kind"] == "note"]
        self.assertEqual(notes, [1, 3])
        status, limited = self.get(f"/api/projects/{pid}/events?task={t1['id']}&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(len(limited["events"]), 1)
        self.assertEqual(limited["events"][0]["payload"]["i"], 3)

    def test_telemetry_and_health_telemetry(self):
        project = self.make_project("telemetry")
        pid = project["id"]
        self.store.log_inference(pid, None, "developer", "m", 512, 64, 25, "ok")
        status, tel = self.get("/api/telemetry")
        self.assertEqual(status, 200)
        self.assertGreater(tel["db_bytes"], 0)
        self.assertIn("ram_total_bytes", tel)
        self.assertIn("ram_used_bytes", tel)
        if tel["ram_total_bytes"] is not None:
            self.assertGreater(tel["ram_total_bytes"], 0)
        self.assertEqual(tel["last_prompt_tokens"], 512)
        status, health = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertIn("telemetry", health)
        self.assertGreater(health["telemetry"]["db_bytes"], 0)
        status, detail = self.get(f"/api/projects/{pid}")
        self.assertEqual(status, 200)
        self.assertIn("counters", detail)
        self.assertEqual(detail["last_prompt_tokens"], 512)

    def test_static_prefix_collision_rejected(self):
        sibling = self.tmp / "web2"
        sibling.mkdir()
        (sibling / "secret.txt").write_text("top-secret", encoding="utf-8")
        req = urllib.request.Request(self.server.url + "/../web2/secret.txt")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 404)

    def test_policy_put_accepts_project_name(self):
        project = self.make_project("by-name-policy")
        req = urllib.request.Request(
            self.server.url + "/api/projects/by-name-policy/policy",
            data=json.dumps({"max_model_calls_per_task": 7}).encode(),
            headers={"X-APE-Token": self.server.token,
                     "Content-Type": "application/json"}, method="PUT")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(
            self.store.get_policy(project["id"])["max_model_calls_per_task"], 7)

    def test_broker_notify_fast_push(self):
        project = self.make_project("fast-push")
        pid = project["id"]
        # Use a long fallback interval to prove notify() pushes immediately.
        self.server.broker.interval_s = 10.0
        ws = WsTestClient("127.0.0.1", self.server.port, self.server.token)
        self.assertTrue(ws.upgraded)
        # Drain hello frame
        ws.collect(timeout=1.0, until=lambda f: f["opcode"] == 1 and b'"hello"' in f["payload"])
        t0 = time.monotonic()
        self.post(f"/api/projects/{pid}/control", {"command": "pause"})
        frames = ws.collect(timeout=1.5, until=lambda f: (
            f["opcode"] == 1 and b'"command"' in f["payload"]))
        elapsed = time.monotonic() - t0
        self.assertTrue(frames, "no pushed event frame received")
        self.assertLess(elapsed, 1.0)
        ws.close()


class TestControlAndRunner(ServerTestBase):
    def test_start_runs_project_to_completion(self):
        project = self.make_project("runner")
        pid = project["id"]
        self.fake.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "inspected repo"},
        )
        status, payload = self.post(f"/api/projects/{pid}/control",
                                    {"command": "start", "reason": "test"})
        self.assertEqual(status, 200)
        done = wait_for(lambda: self.store.get_project(pid)["status"] == "completed",
                        timeout=30)
        self.assertTrue(done)
        task = self.store.list_tasks(pid)[0]
        self.assertEqual(task["status"], TaskState.COMPLETED.value)
        kinds = [e["kind"] for e in self.store.recent_events(pid, limit=100)]
        self.assertIn("command", kinds)
        self.assertIn("run_finished", kinds)

    def test_second_project_start_conflict_409(self):
        """Mission §13.1: a second agent spawn attempt through the API."""
        self.fake.latency_s = 0.4
        project_a = self.make_project("proj-a")
        pid_a = project_a["id"]
        self.fake.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "done"},
        )
        self.post(f"/api/projects/{pid_a}/control", {"command": "start"})
        project_b = self.make_project("proj-b")
        pid_b = project_b["id"]
        status, payload = self.post(f"/api/projects/{pid_b}/control",
                                    {"command": "start"})
        self.assertEqual(status, 409)
        self.assertIn("active", json.dumps(payload).lower())

    def test_pause_at_task_boundary(self):
        """Pause issued while task 1 runs applies at the boundary."""
        self.fake.latency_s = 0.4
        project = self.make_project("boundary")
        pid = project["id"]
        task2 = self.store.add_task(pid, "Second task", "developer",
                                     description="second", expected_outcome="done")
        self.store.transition(task2["id"], TaskState.READY, "test setup")
        self.fake.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "task one"},
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "task two"},
        )
        self.post(f"/api/projects/{pid}/control", {"command": "start"})
        time.sleep(0.2)
        status, _ = self.post(f"/api/projects/{pid}/control",
                               {"command": "pause", "source": "second-interface"})
        self.assertEqual(status, 200)
        paused = wait_for(
            lambda: self.store.get_project(pid)["status"] == "paused", timeout=15)
        self.assertTrue(paused)
        ordered = self.store.list_tasks(pid)
        # Wave 2 checks should_stop both inside run_task() (cycle boundary)
        # and between tasks (task boundary), so task 1 may pause while RUNNING
        # or immediately after completing; task 2 must never complete.
        self.assertIn(ordered[0]["status"],
                      (TaskState.RUNNING.value, TaskState.COMPLETED.value))
        self.assertNotEqual(ordered[1]["status"], TaskState.COMPLETED.value)
        # control consumed back to idle
        self.assertEqual(self.client.control_state(pid)[1]["desired_state"], "idle")

    def test_conflicting_start_and_pause_two_clients(self):
        """Mission §13.14: conflicting commands converge, history records both."""
        project = self.make_project("conflict")
        pid = project["id"]
        task = self.store.list_tasks(pid)[0]
        self.store.transition(task["id"], TaskState.READY, "test setup")
        self.store.transition(task["id"], TaskState.RUNNING, "interrupted")
        ctl_web = ControlPlane(self.store)
        ctl_cli = ControlPlane(self.store)
        ctl_web.command(pid, "pause", source="web")
        self.fake.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "resumed"},
        )
        # second client: start wins (last write) and re-arms the runner
        status, payload = self.client.control(pid, "start", source="cli")
        self.assertEqual(status, 200)
        done = wait_for(lambda: self.store.get_project(pid)["status"] == "completed",
                        timeout=30)
        self.assertTrue(done)
        # Control commands only: the execution engine records its own git
        # command events under the same kind, and the run emits more than 20
        # events, so widen the window and filter on the control payload.
        commands = [e["payload"]["command"] for e in self.store.recent_events(pid, limit=200)
                    if e["kind"] == "command" and "desired" in e["payload"]]
        self.assertIn("pause", commands)
        self.assertIn("start", commands)

    def test_recover_endpoint(self):
        project = self.make_project("recover")
        pid = project["id"]
        task = self.store.list_tasks(pid)[0]
        self.store.transition(task["id"], TaskState.READY, "test setup")
        self.store.transition(task["id"], TaskState.RUNNING, "interrupted")
        status, payload = self.post(f"/api/projects/{pid}/recover", {})
        self.assertEqual(status, 200)
        self.assertTrue(any("recovered" in n for n in payload["recovered"]))

    def test_runner_is_server_owned(self):
        """Mission §13.11/12: clients close; the runner keeps executing."""
        project = self.make_project("server-owned")
        pid = project["id"]
        self.fake.queue(
            {"action": "run", "command": "git status --porcelain"},
            {"action": "claim_complete", "summary": "inspected"},
        )
        self.client.control(pid, "start")
        # no client waits on anything; poll through a fresh connection only
        poller = ApiClient(self.server.url, token=self.server.token)
        done = wait_for(lambda: poller.project(pid)[1]["project"]["status"] == "completed",
                        timeout=30)
        self.assertTrue(done)


class TestWebSocket(ServerTestBase):
    def test_ws_stream_events(self):
        project = self.make_project("ws-stream")
        pid = project["id"]
        ws = WsTestClient("127.0.0.1", self.server.port, self.server.token)
        self.assertTrue(ws.upgraded)
        # issue a command through the API; the broker should broadcast it
        self.post(f"/api/projects/{pid}/control", {"command": "pause"})
        frames = ws.collect(timeout=5, until=lambda f: (
            f["opcode"] == 1 and b'"command"' in f["payload"]))
        self.assertTrue(frames, "no event frame received")
        # The hello frame carries no "kind"; only event frames do.
        kinds = [json.loads(f["payload"]).get("kind") for f in frames
                 if f["opcode"] == 1]
        self.assertIn("command", kinds)
        ws.close()

    def test_ws_reconnect_catchup(self):
        """Mission §13.13: reconnect restores state via the REST cursor."""
        project = self.make_project("ws-reconnect")
        pid = project["id"]
        ws = WsTestClient("127.0.0.1", self.server.port, self.server.token)
        self.assertTrue(ws.upgraded)
        hello = ws.collect(timeout=2)
        self.assertTrue(any(b'"hello"' in f["payload"] for f in hello
                            if f["opcode"] == 1))
        ws.close()
        # events recorded while disconnected
        cursor = 0
        events = self.get(f"/api/projects/{pid}/events?limit=500")[1]["events"]
        if events:
            cursor = events[-1]["id"]
        self.store.add_event(pid, None, "disconnected_marker", {"n": 1})
        self.store.add_event(pid, None, "after_marker", {"n": 2})
        caught = self.get(f"/api/projects/{pid}/events?after={cursor}&limit=500")[1]
        kinds = [e["kind"] for e in caught["events"]]
        self.assertIn("disconnected_marker", kinds)
        self.assertIn("after_marker", kinds)

    def test_ws_handshake_requires_token(self):
        ws = WsTestClient("127.0.0.1", self.server.port, "")
        self.assertFalse(ws.upgraded)
        ws.close()

    def test_ws_ping_pong(self):
        ws = WsTestClient("127.0.0.1", self.server.port, self.server.token)
        ws.send_frame(b"keepalive", opcode=9)
        frames = ws.collect(timeout=3, until=lambda f: f["opcode"] == 10)
        self.assertTrue(any(f["opcode"] == 10 for f in frames))
        ws.close()


class TestCliOverApi(ServerTestBase):
    def run_cli(self, argv) -> tuple[int, str]:
        buf = StringIO()
        with redirect_stdout(buf):
            code = apicli.main(argv)
        return code, buf.getvalue()

    def cli_args(self, *rest) -> list[str]:
        return ["--data-dir", str(self.env["data_dir"]),
                "--api-url", self.server.url,
                "--api-token", self.server.token, *rest]

    def test_cli_project_lifecycle(self):
        code, out = self.run_cli(self.cli_args(
            "project", "create", "--name", "cli-demo",
            "--objective", "created through the CLI",
            "--workspace", str(self.env["workspace"])))
        self.assertEqual(code, 0)
        self.assertIn("created", out)
        pid = out.split("project ")[1].split(" created")[0].strip()
        code, out = self.run_cli(self.cli_args("project", "list"))
        self.assertEqual(code, 0)
        self.assertIn(pid, out)
        code, out = self.run_cli(self.cli_args("project", "status", pid))
        self.assertEqual(code, 0)
        self.assertIn("task counts", out)
        # pause with nothing in flight: applied immediately
        code, out = self.run_cli(self.cli_args("project", "pause", pid))
        self.assertEqual(code, 0)
        self.assertIn("pause accepted", out)
        self.assertEqual(self.store.get_project(pid)["status"], "paused")
        code, out = self.run_cli(self.cli_args("project", "resume", pid))
        self.assertEqual(code, 0)
        self.assertIn("resume accepted", out)

    def test_cli_logs_inference_and_service_status(self):
        project = self.make_project("cli-logs")
        pid = project["id"]
        code, out = self.run_cli(self.cli_args("logs", pid, "--limit", "5"))
        self.assertEqual(code, 0)
        self.assertIn("#", out)
        code, out = self.run_cli(self.cli_args("inference", "health"))
        self.assertEqual(code, 0)
        self.assertIn("strata", out)
        code, out = self.run_cli(self.cli_args("status"))
        self.assertEqual(code, 0)
        self.assertIn("service: ok", out)

    def test_cli_status_without_project_is_service_status(self):
        code, out = self.run_cli(self.cli_args("status"))
        self.assertEqual(code, 0)
        self.assertIn("service: ok", out)


if __name__ == "__main__":
    unittest.main()
