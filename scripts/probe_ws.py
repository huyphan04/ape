"""Live WS probe for the v2.1 backend defects (ping/pong, hello, stream).

Starts a real ApeServer with a fake Strata gateway, connects a raw socket,
dumps every frame received, sends a ping, then issues a control command and
dumps the frames that follow. Writes data/probe-ws.txt.
"""

from __future__ import annotations

import json
import socket
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from helpers import FakeStrataServer, make_env  # noqa: E402

from ape.app.intake import create_project  # noqa: E402
from ape.domain.policy import Policy  # noqa: E402
from ape.delivery.server import ApeServer, decode_frame  # noqa: E402


def main() -> None:
    out: list[str] = []

    def log(text: str) -> None:
        out.append(text)

    env = make_env(REPO / "data" / "probe-ws-env",
                   workspace_files={"README.md": "# p\n"})
    fake = FakeStrataServer().start()
    store = env["store"]
    web = REPO / "data" / "probe-ws-web"
    web.mkdir(exist_ok=True)
    (web / "index.html").write_text("<html>dashboard</html>", encoding="utf-8")
    server = ApeServer(env["data_dir"], port=0, strata_url=fake.url, web_dir=web)
    server.serve()
    project = create_project(store, Policy(store), "probe", "obj",
                             str(env["workspace"]))
    pid = project["id"]

    s = socket.create_connection(("127.0.0.1", server.port), timeout=3)
    s.settimeout(3)
    key = "MDcyNjgxMjM0NTY3ODkwMTIzNDU2Nw=="
    s.sendall((
        f"GET /ws?token={server.token} HTTP/1.1\r\n"
        "Host: x\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            break
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    log("HEAD: " + head.decode("utf-8", "replace").replace("\r\n", " | ")[:200])
    log("REST bytes: %d  repr[:120]: %r" % (len(rest), rest[:120]))
    frames: list[dict] = []
    while True:
        frame, consumed = decode_frame(rest)
        if frame is None:
            break
        rest = rest[consumed:]
        frames.append(frame)
        log("FRAME opcode=%d fin=%s len=%d payload[:100]=%r"
            % (frame["opcode"], frame["fin"], len(frame["payload"]),
               frame["payload"][:100]))
    log("--- send ping ---")
    mask = bytes([0x01, 0x02, 0x03, 0x04])
    payload = b"keepalive"
    headf = bytearray([0x89, 0x80 | len(payload)])
    headf += mask
    masked = bytes(p ^ mask[i % 4] for i, p in enumerate(payload))
    s.sendall(bytes(headf) + masked)
    time.sleep(1.0)
    try:
        more = s.recv(4096)
    except socket.timeout:
        more = b""
        log("ping recv: timeout")
    log("AFTER PING: %d bytes repr[:120]: %r" % (len(more), more[:120]))
    b = more
    while True:
        frame, consumed = decode_frame(b)
        if frame is None:
            break
        b = b[consumed:]
        log("PING FRAME opcode=%d payload[:60]=%r"
            % (frame["opcode"], frame["payload"][:60]))
    log("--- post control pause ---")
    req = urllib.request.Request(
        server.url + f"/api/projects/{pid}/control",
        data=json.dumps({"command": "pause"}).encode(),
        headers={"X-APE-Token": server.token,
                 "Content-Type": "application/json"})
    try:
        status = urllib.request.urlopen(req, timeout=5).status
    except Exception as exc:
        status = f"err {exc}"
    log("POST status: %s" % status)
    time.sleep(2.0)
    try:
        more2 = s.recv(4096)
    except socket.timeout:
        more2 = b""
        log("post recv: timeout")
    log("AFTER POST: %d bytes" % len(more2))
    b = more2
    while True:
        frame, consumed = decode_frame(b)
        if frame is None:
            break
        b = b[consumed:]
        log("POST FRAME opcode=%d len=%d payload[:120]=%r"
            % (frame["opcode"], len(frame["payload"]), frame["payload"][:120]))
    s.close()
    server.stop()
    fake.stop()
    text = "\n".join(out)
    (REPO / "data" / "probe-ws.txt").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
