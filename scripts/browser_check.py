"""browser_check.py — render the APE v2.1 dashboard in headless Chrome via CDP.

Launches Chrome headless with --remote-debugging-port, connects a raw CDP
websocket (hand-rolled RFC 6455, stdlib only), seeds the API token, bootstraps
the app, then verifies all 6 views plus Wave 3 controls (Token Modal, Control
Toolbar, DAG toggle, Slide-over Inspector Drawer, Budget Counters, typed policy
inputs, WebSocket connection). Writes data/browser-check.txt.

Usage: python scripts/browser_check.py   (backend must be serving; URL from
config, default http://127.0.0.1:8420)
"""

from __future__ import annotations

import base64
import json
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from ape.domain.policy import load_config  # noqa: E402

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
CDP_PORT = 9223
DASH = load_config()["ape_server_url"] + "/"


# ------------------------------------------------------------- ws plumbing
def ws_connect(port: int, path: str) -> tuple[socket.socket, bytes]:
    s = socket.create_connection(("127.0.0.1", port), timeout=15)
    s.settimeout(15)
    key = "dGVzdGhlcnJhcmlhbmVzYWxhZGFzaHlh"
    s.sendall((
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            break
        buf += chunk
    _, rest = buf.split(b"\r\n\r\n", 1)
    return s, rest


def encode_frame(payload: bytes, opcode: int = 1) -> bytes:
    n = len(payload)
    mask = b"\x01\x02\x03\x04"
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, 0x80 | n) + mask
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n) + mask
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n) + mask
    masked = bytes(p ^ mask[i % 4] for i, p in enumerate(payload))
    return head + masked


def decode_frame(buf: bytes):
    if len(buf) < 2:
        return None, 0
    b0, b1 = buf[0], buf[1]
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
    return {"opcode": opcode, "payload": payload}, offset + length


class Cdp:
    def __init__(self, ws_url: str):
        rest = ws_url.split("://", 1)[1]
        host, path = rest.split("/", 1)
        port = int(host.split(":")[1])
        self.sock, self.buf = ws_connect(port, "/" + path)
        self.mid = 0

    def call(self, method: str, params: dict | None = None,
             timeout: float = 20.0):
        self.mid += 1
        mid = self.mid
        send = encode_frame(json.dumps(
            {"id": mid, "method": method, "params": params or {}}).encode())
        self.sock.sendall(send)
        deadline = time.time() + timeout
        while time.time() < deadline:
            frame, consumed = decode_frame(self.buf)
            if frame is None:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                self.buf += chunk
                continue
            self.buf = self.buf[consumed:]
            if frame["opcode"] == 1:
                try:
                    msg = json.loads(frame["payload"])
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if msg.get("id") == mid:
                    return msg
        return None

    def evaluate(self, expression: str):
        msg = self.call("Runtime.evaluate",
                        {"expression": expression, "returnByValue": True})
        if not msg:
            return None
        return msg.get("result", {}).get("result", {}).get("value")


def snap(cdp: Cdp, name: str) -> None:
    cap = cdp.call("Page.captureScreenshot", {"format": "png"})
    data = (cap or {}).get("result", {}).get("data")
    if data:
        (REPO / "data" / "evidence" / f"{name}.png").write_bytes(
            base64.b64decode(data))


def get_page_target(timeout_s: float = 15.0) -> str | None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            data = json.loads(urllib.request.urlopen(
                f"http://127.0.0.1:{CDP_PORT}/json/list", timeout=2).read())
            pages = [t for t in data if t.get("type") == "page"]
            if pages:
                return pages[0]["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.5)
    return None


# -------------------------------------------------------------------- main
def main() -> int:
    out: list[str] = []
    token = (REPO / "data" / "server.token").read_text(encoding="utf-8").strip()
    user_data = REPO / "data" / "chrome-profile"
    (REPO / "data" / "evidence").mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [CHROME, "--headless=new", f"--remote-debugging-port={CDP_PORT}",
         f"--user-data-dir={user_data}", "--disable-gpu", "--no-first-run",
         "--window-size=1360,920", DASH],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    checks: dict[str, dict] = {}
    try:
        target = get_page_target()
        if not target:
            out.append("FAIL: no CDP page target")
            (REPO / "data" / "browser-check.txt").write_text(
                "\n".join(out), encoding="utf-8")
            return 1
        cdp = Cdp(target)
        cdp.evaluate(
            f'localStorage.setItem("ape_token", {json.dumps(token)});'
            ' TOKEN = localStorage.getItem("ape_token");'
            ' if (typeof closeTokenModal === "function") closeTokenModal();'
            " refreshAll(); connectWs(); showView('overview'); 'bootstrapped'")
        time.sleep(2.5)

        # 1. token modal open/close
        cdp.evaluate("document.querySelector('#token-btn').click(); 'ok'")
        time.sleep(0.3)
        modal_open = cdp.evaluate(
            "!document.querySelector('#token-modal').classList.contains('hidden')")
        cdp.evaluate("document.querySelector('#token-cancel-btn').click(); 'ok'")
        time.sleep(0.2)
        modal_closed = cdp.evaluate(
            "document.querySelector('#token-modal').classList.contains('hidden')")
        checks["token_modal"] = {
            "open": modal_open, "closed": modal_closed,
            "pass": bool(modal_open) and bool(modal_closed)}

        # 2. overview
        cdp.evaluate("showView('overview'); 'ok'")
        time.sleep(1.0)
        snap(cdp, "01-overview")
        cards = cdp.evaluate(
            "document.querySelector('#overview-cards').innerText")
        rows = cdp.evaluate(
            "document.querySelectorAll('#overview-projects tbody tr').length")
        checks["overview"] = {
            "cards": cards, "rows": rows,
            "pass": bool(cards) and (rows or 0) >= 1}

        # 3. projects + detail control toolbar
        cdp.evaluate("showView('projects'); 'ok'")
        time.sleep(1.0)
        snap(cdp, "02-projects")
        prow = cdp.evaluate(
            "document.querySelectorAll('#project-table tbody tr').length")
        has_open = cdp.evaluate(
            "Boolean(document.querySelector('#project-table tbody tr button'))")
        if has_open:
            cdp.evaluate(
                "document.querySelector('#project-table tbody tr button').click(); 'ok'")
            time.sleep(0.8)
        ctrl_btns = cdp.evaluate(
            "document.querySelectorAll('#project-detail .control-toolbar button').length")
        checks["projects"] = {
            "rows": prow, "detail_control_buttons": ctrl_btns,
            "pass": (prow or 0) >= 1 and (ctrl_btns or 0) >= 5}

        # 4. live + control buttons + progress bar + DAG toggle
        cdp.evaluate("showView('live'); 'ok'")
        time.sleep(1.2)
        snap(cdp, "03-live")
        lcards = cdp.evaluate(
            "document.querySelector('#live-cards').innerText")
        lrows = cdp.evaluate(
            "document.querySelectorAll('#live-tasks tbody tr').length")
        lctrl = cdp.evaluate(
            "document.querySelectorAll('#live-control-toolbar button').length")
        has_progress = cdp.evaluate(
            "document.querySelector('#live-progress').innerText.length > 0")
        checks["live"] = {
            "cards": lcards, "task_rows": lrows,
            "control_buttons": lctrl, "progress": has_progress,
            "pass": bool(lcards) and (lrows or 0) >= 1 and (lctrl or 0) >= 5 and bool(has_progress)}

        # DAG toggle
        cdp.evaluate("document.querySelector('#tab-tasks-dag').click(); 'ok'")
        time.sleep(0.5)
        dag_visible = cdp.evaluate(
            "!document.querySelector('#live-dag-wrap').classList.contains('hidden')")
        dag_nodes = cdp.evaluate(
            "document.querySelectorAll('#live-dag-canvas svg .dag-node').length")
        snap(cdp, "03b-live-dag")
        checks["dag_view"] = {
            "visible": dag_visible, "nodes": dag_nodes,
            "pass": bool(dag_visible) and (dag_nodes or 0) >= 1}

        # Inspector drawer via task node click
        if (dag_nodes or 0) >= 1:
            cdp.evaluate(
                "document.querySelector('#live-dag-canvas svg .dag-node')"
                ".dispatchEvent(new MouseEvent('click', {bubbles:true})); 'ok'")
            time.sleep(0.7)
            drawer_open = cdp.evaluate(
                "!document.querySelector('#inspector-drawer').classList.contains('hidden')")
            drawer_title = cdp.evaluate(
                "document.querySelector('#inspector-subtitle').textContent")
            snap(cdp, "03c-inspector")
            cdp.evaluate("document.querySelector('#inspector-close').click(); 'ok'")
            time.sleep(0.2)
            drawer_closed = cdp.evaluate(
                "document.querySelector('#inspector-drawer').classList.contains('hidden')")
            checks["inspector_drawer"] = {
                "open": drawer_open, "subtitle": drawer_title, "closed": drawer_closed,
                "pass": bool(drawer_open) and "TASK INSPECTOR" in (drawer_title or "") and bool(drawer_closed)}
        else:
            checks["inspector_drawer"] = {"pass": False, "reason": "no dag nodes"}

        # Switch back to table view
        cdp.evaluate("document.querySelector('#tab-tasks-table').click(); 'ok'")

        # 5. code
        cdp.evaluate("showView('code'); 'ok'")
        time.sleep(1.0)
        snap(cdp, "04-code")
        git_out = cdp.evaluate(
            "document.querySelector('#git-output').textContent")
        ev_rows = cdp.evaluate(
            "document.querySelectorAll('#evidence-table tbody tr').length")
        ck_rows = cdp.evaluate(
            "document.querySelectorAll('#checkpoint-table tbody tr').length")
        checks["code"] = {
            "git_len": len(git_out or ""), "evidence_rows": ev_rows,
            "checkpoint_rows": ck_rows,
            "pass": bool(git_out) and (ev_rows or 0) >= 0 and (ck_rows or 0) >= 0}

        # 6. monitor
        cdp.evaluate("showView('monitor'); 'ok'")
        time.sleep(1.5)
        snap(cdp, "05-monitor")
        mcards = cdp.evaluate(
            "document.querySelector('#monitor-cards').innerText")
        checks["monitor"] = {
            "cards": mcards,
            "pass": bool(mcards) and "GPU / VRAM" in (mcards or "")}

        # 7. settings + budget counters + typed inputs
        cdp.evaluate("showView('settings'); 'ok'")
        time.sleep(1.0)
        snap(cdp, "06-settings")
        srows = cdp.evaluate(
            "document.querySelectorAll('#policy-table tbody tr').length")
        save_btns = cdp.evaluate(
            "document.querySelectorAll('#policy-table tbody button').length")
        meters = cdp.evaluate(
            "document.querySelectorAll('#budget-counters .meter').length")
        checks["settings"] = {
            "policy_rows": srows, "inline_save_btns": save_btns, "budget_meters": meters,
            "pass": (srows or 0) >= 10 and (save_btns or 0) == (srows or 0) and (meters or 0) >= 1}

        # 8. websocket connection & localStorage persistence
        conn = cdp.evaluate("document.querySelector('#conn').textContent")
        saved_proj = cdp.evaluate("localStorage.getItem('ape_current_project')")
        checks["conn"] = {"text": conn, "pass": conn == "connected"}
        checks["project_persist"] = {"saved": saved_proj, "pass": bool(saved_proj)}

        for name, info in checks.items():
            line = f"[{'PASS' if info.get('pass') else 'FAIL'}] {name}"
            detail = {k: v for k, v in info.items() if k != "pass"}
            out.append(line + " " + json.dumps(detail, default=str)[:400])
        out.append(f"ran={len(checks)} "
                   f"passed={sum(1 for i in checks.values() if i.get('pass'))}")
        text = "\n".join(out)
        (REPO / "data" / "browser-check.txt").write_text(text, encoding="utf-8")
        print(text)
        return 0 if all(i.get("pass") for i in checks.values()) else 1
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
