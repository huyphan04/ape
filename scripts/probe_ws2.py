"""Probe WS frames through the test's own WsTestClient (ping, stream)."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from helpers import FakeStrataServer, make_env  # noqa: E402

from ape.intake import create_project  # noqa: E402
from ape.policy import Policy  # noqa: E402
from ape.server import ApeServer  # noqa: E402
from test_server import WsTestClient  # noqa: E402


def main() -> None:
    env = make_env(REPO / "data" / "probe-ws2-env",
                   workspace_files={"README.md": "# p\n"})
    fake = FakeStrataServer().start()
    store = env["store"]
    web = REPO / "data" / "probe-ws2-web"
    web.mkdir(exist_ok=True)
    (web / "index.html").write_text("<html>dashboard</html>", encoding="utf-8")
    server = ApeServer(env["data_dir"], port=0, strata_url=fake.url, web_dir=web)
    server.serve()
    project = create_project(store, Policy(store), "probe2", "obj",
                             str(env["workspace"]))
    pid = project["id"]

    print("=== ping via WsTestClient ===")
    ws = WsTestClient("127.0.0.1", server.port, server.token)
    print("upgraded:", ws.upgraded)
    ws.send_frame(b"keepalive", opcode=9)
    frames = ws.collect(timeout=3, until=lambda f: f["opcode"] == 10)
    print("frames:", len(frames))
    for f in frames:
        print("  opcode=%d len=%d payload[:80]=%r"
              % (f["opcode"], len(f["payload"]), f["payload"][:80]))
    ws.close()

    print("=== stream via WsTestClient ===")
    ws2 = WsTestClient("127.0.0.1", server.port, server.token)
    print("upgraded:", ws2.upgraded)
    req = urllib.request.Request(
        server.url + f"/api/projects/{pid}/control",
        data=json.dumps({"command": "pause"}).encode(),
        headers={"X-APE-Token": server.token,
                 "Content-Type": "application/json"})
    print("post status:", urllib.request.urlopen(req, timeout=5).status)
    frames2 = ws2.collect(timeout=5, until=lambda f: (
        f["opcode"] == 1 and b'"command"' in f["payload"]))
    print("frames:", len(frames2))
    for f in frames2:
        print("  opcode=%d len=%d payload[:100]=%r"
              % (f["opcode"], len(f["payload"]), f["payload"][:100]))
    ws2.close()
    server.stop()
    fake.stop()


if __name__ == "__main__":
    main()