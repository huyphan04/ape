"""evidence_shot.py — screenshot a URL in headless Chrome via CDP (full page).

Usage: python scripts/evidence_shot.py <url> <out.png> [width] [height]
"""
from __future__ import annotations

import base64
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_check import CHROME, Cdp, CDP_PORT, get_page_target  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    url = argv[1]
    out = Path(argv[2])
    w = argv[3] if len(argv) > 3 else "1280"
    h = argv[4] if len(argv) > 4 else "900"
    proc = subprocess.Popen(
        [CHROME, "--headless=new", f"--remote-debugging-port={CDP_PORT}",
         f"--user-data-dir={REPO / 'data' / 'chrome-profile'}",
         "--disable-gpu", "--no-first-run", f"--window-size={w},{h}", url],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        target = get_page_target()
        if not target:
            print("FAIL: no CDP page target")
            return 1
        cdp = Cdp(target)
        time.sleep(1.5)
        msg = cdp.call("Page.captureScreenshot",
                       {"format": "png", "captureBeyondViewport": True})
        data = (msg or {}).get("result", {}).get("data")
        if not data:
            print("FAIL: no screenshot data")
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(base64.b64decode(data))
        print(f"{out} bytes={out.stat().st_size}")
        return 0
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
