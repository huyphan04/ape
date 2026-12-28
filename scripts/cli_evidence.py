"""cli_evidence.py — render data/reverify-cli.txt into a terminal-style HTML page.

Reads the recorded CLI-over-API verification output (### command headers) and
writes data/evidence/cli-evidence.html for a CDP screenshot.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

CSS = """
*{box-sizing:border-box}body{margin:0;background:#0c0c0c;color:#d6d6d6;
font:13px/1.5 Consolas,'Cascadia Mono',monospace;padding:24px}
h1{font-size:16px;color:#e8e8e8;margin:0 0 4px}
.meta{color:#8a8a8a;margin:0 0 18px}
section{border:1px solid #2a2a2a;border-radius:6px;padding:12px 14px;margin:0 0 14px;background:#111}
.cmd{color:#7fd181;font-weight:700;margin-bottom:8px}
pre{margin:0;white-space:pre-wrap;color:#d6d6d6}
"""


def main() -> int:
    src = (REPO / "data" / "reverify-cli.txt").read_text(encoding="utf-8")
    sections = []
    for block in re.split(r"^### ", src, flags=re.M):
        block = block.strip("\n")
        if not block:
            continue
        cmd, _, out = block.partition("\n")
        sections.append(
            f'<section><div class="cmd">$ {html.escape(cmd.strip())}</div>'
            f"<pre>{html.escape(out.strip())}</pre></section>")
    page = f"""<!doctype html>
<html><head><meta charset="utf-8">
<title>APE CLI-over-API verification evidence</title>
<style>{CSS}</style></head>
<body>
<h1>APE CLI-over-API verification — 2026-12-28</h1>
<p class="meta">Backend serve 127.0.0.1:8420 &middot; data dir E:\\job\\ape\\data &middot; commands run from E:\\job\\ape</p>
{''.join(sections)}
</body></html>
"""
    out = REPO / "data" / "evidence" / "cli-evidence.html"
    out.write_text(page, encoding="utf-8")
    print(f"{len(sections)} sections -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
