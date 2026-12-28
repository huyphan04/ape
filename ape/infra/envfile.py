"""Minimal .env loader (stdlib only, ADR-002).

Parses dotenv text and seeds os.environ once at package import, so every
entry point (CLI, serve, scripts, tests) sees the same environment.
Precedence chain at the config boundary: config.json > process env > .env >
code defaults.
"""

from __future__ import annotations

import os
from pathlib import Path


def parse_env_text(text: str) -> dict[str, str]:
    """Parse dotenv text into {NAME: value}.

    Blank lines, # comments, and optional export prefixes are skipped.
    Surrounding matching single or double quotes are stripped. Lines
    without '=' are skipped. Last duplicate name wins.
    """
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()
        name, sep, value = line.partition("=")
        if not sep:
            continue
        name = name.strip()
        if not name:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        out[name] = value
    return out


def load_env_file(path: Path) -> dict[str, str]:
    """Parse the file at path and seed os.environ without clobbering.

    A variable already present in os.environ keeps its process value.
    A missing or unreadable file yields {}. Returns the parsed entries.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return {}
    parsed = parse_env_text(text)
    for name, value in parsed.items():
        os.environ.setdefault(name, value)
    return parsed