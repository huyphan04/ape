"""APE API client (stdlib urllib).

The CLI client mode and the test suite talk to the Backend through this
client; the Web Dashboard talks to it through fetch. rfc-v2.1 §4.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

from ape.domain.policy import DATA_DIR


class ApiError(Exception):
    def __init__(self, status: int, payload):
        super().__init__(f"HTTP {status}: {json.dumps(payload, default=str)[:300]}")
        self.status = status
        self.payload = payload


class ApiClient:
    def __init__(self, url: str = "http://127.0.0.1:8420", token: str = "",
                  data_dir: Path | str = DATA_DIR):
        self.url = url.rstrip("/")
        self.data_dir = Path(data_dir)
        if not token:
            token = os.environ.get("APE_TOKEN", "").strip()
        if not token:
            token_file = self.data_dir / "server.token"
            if token_file.exists():
                token = token_file.read_text(encoding="utf-8").strip()
        self.token = token

    # ------------------------------------------------------------- plumbing
    def request(self, method: str, path: str, body=None) -> tuple[int, object]:
        data = None
        headers = {"X-APE-Token": self.token}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.url + path, data=data, headers=headers,
                                     method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
                return resp.status, _parse(raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, _parse(raw)
        except urllib.error.URLError as exc:
            raise ApiError(0, {"error": "connection failed",
                                "detail": str(exc.reason)}) from exc

    # -------------------------------------------------------------- helpers
    def health(self, strata: bool = False) -> tuple[int, object]:
        return self.request("GET", "/api/health" + ("?strata=1" if strata else ""))

    def projects(self):
        return self.request("GET", "/api/projects")

    def create_project(self, name, objective, workspace, requirements=None,
                       acceptance=None):
        return self.request("POST", "/api/projects", {
            "name": name, "objective": objective, "workspace": workspace,
            "requirements": requirements or [], "acceptance": acceptance or []})

    def project(self, pid):
        return self.request("GET", f"/api/projects/{pid}")

    def tasks(self, pid):
        return self.request("GET", f"/api/projects/{pid}/tasks")

    def deps(self, pid):
        return self.request("GET", f"/api/projects/{pid}/deps")

    def events(self, pid, after: int = 0, limit: int = 50, task=None):
        path = (f"/api/projects/{pid}/events?after={after}&limit={limit}"
                + (f"&task={task}" if task else ""))
        return self.request("GET", path)

    def evidence(self, pid):
        return self.request("GET", f"/api/projects/{pid}/evidence")

    def checkpoints(self, pid):
        return self.request("GET", f"/api/projects/{pid}/checkpoints")

    def git(self, pid, view: str = "status"):
        return self.request("GET", f"/api/projects/{pid}/git?view={view}")

    def inference(self, pid):
        return self.request("GET", f"/api/projects/{pid}/inference")

    def policy(self, pid):
        return self.request("GET", f"/api/projects/{pid}/policy")

    def policy_set(self, pid, mapping: dict):
        return self.request("PUT", f"/api/projects/{pid}/policy", mapping)

    def control(self, pid, command: str, reason: str = "", source: str = "cli"):
        return self.request("POST", f"/api/projects/{pid}/control", {
            "command": command, "reason": reason, "source": source})

    def control_state(self, pid):
        return self.request("GET", f"/api/projects/{pid}/control")

    def recover(self, pid):
        return self.request("POST", f"/api/projects/{pid}/recover", {})


def _parse(raw: bytes):
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"raw": raw.decode("utf-8", "replace")}