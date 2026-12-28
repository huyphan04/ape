"""clean_drive.py — drive the control lifecycle against a running APE Backend.

Usage: python scripts/clean_drive.py [--url URL] [--token-file PATH]
       [--workspace DIR] [--name NAME]

Sequence: health, project list, create a scratch project through the API,
control start/pause/resume/stop with convergence checks, final project state.
Writes data/clean-drive.txt. Stdlib only (ADR-002).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ape.delivery.client import ApiClient  # noqa: E402
from ape.domain.policy import load_config  # noqa: E402


def main(argv: list[str]) -> int:
    url = load_config()["ape_server_url"]
    token_file = REPO / "data" / "server.token"
    workspace = str(REPO / "cli-verify")
    name = "clean-drive"
    args = argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--url":
            url = args[i + 1]
            i += 2
        elif args[i] == "--token-file":
            token_file = Path(args[i + 1])
            i += 2
        elif args[i] == "--workspace":
            workspace = args[i + 1]
            i += 2
        elif args[i] == "--name":
            name = args[i + 1]
            i += 2
        else:
            raise SystemExit(f"unknown arg: {args[i]}")
    token = token_file.read_text(encoding="utf-8").strip()
    client = ApiClient(url, token=token)
    out: list[str] = []

    def log(text: str) -> None:
        out.append(text)
        print(text)

    status, payload = client.health()
    log(f"health: HTTP {status} version={payload.get('version')} "
        f"execution_active={payload.get('execution_active')}")

    status, payload = client.projects()
    rows = [(p["id"], p["name"], p["status"]) for p in payload["projects"]]
    log(f"projects ({len(rows)}): {rows}")

    pid = None
    for p in payload["projects"]:
        if p["name"] == name:
            pid = p["id"]
            log(f"reusing {pid} [{p['status']}]")
            break
    if pid is None:
        status, payload = client.create_project(name, "control-lifecycle drive",
                                                workspace)
        log(f"create: HTTP {status} id={payload.get('id')}")
        pid = payload["id"]

    def wait(pred, timeout_s: float) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if pred():
                return True
            time.sleep(1.0)
        return False

    def wait_runner(timeout_s: float = 30.0) -> bool:
        return wait(lambda: bool(
            client.project(pid)[1].get("active_execution")), timeout_s)

    def wait_idle(timeout_s: float = 120.0) -> bool:
        return wait(lambda: client.control_state(pid)[1].get("desired_state")
                    == "idle", timeout_s)

    def control(command: str) -> None:
        status, payload = client.control(pid, command)
        ctrl = payload.get("control", {})
        if command in ("start", "resume"):
            settled = wait_runner()
        else:
            settled = wait_idle()
        log(f"control {command}: HTTP {status} gen={ctrl.get('generation')} "
            f"active={payload.get('active_execution')} settled={settled}")

    control("start")
    time.sleep(3)
    control("pause")
    time.sleep(2)
    control("resume")
    time.sleep(3)
    control("stop")

    status, payload = client.project(pid)
    p = payload["project"]
    ctrl = payload["control"]
    log(f"final: status={p['status']} desired={ctrl['desired_state']} "
        f"gen={ctrl['generation']} active={payload['active_execution']}")
    log(f"final tasks: {payload['task_counts']}")
    (REPO / "data" / "clean-drive.txt").write_text("\n".join(out),
                                                  encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
