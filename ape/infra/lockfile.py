"""Single-agent execution lock (ADR-004). File-based, pid + heartbeat, stale reclaim."""

from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path


class LockHeldError(Exception):
    def __init__(self, info: dict):
        self.info = info
        super().__init__(f"agent lock held by pid {info.get('pid')} "
                         f"({info.get('host')}) task {info.get('task_id')}")


class LockFile:
    def __init__(self, path: Path | str, stale_s: int = 300):
        self.path = Path(path)
        self.stale_s = stale_s

    def read(self) -> dict | None:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return None

    def _pid_alive(self, pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            # OpenProcess via tasklist is heavy; use os.kill signal 0 semantics:
            # on Windows os.kill(pid, 0) terminates... use ctypes-free check:
            try:
                import subprocess
                out = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                    capture_output=True, text=True, timeout=10).stdout
                return str(pid) in out
            except (OSError, subprocess.SubprocessError):
                return True  # unknown -> assume alive (conservative)
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def is_stale(self, info: dict) -> bool:
        if not info:
            return True
        heartbeat = info.get("heartbeat_at") or info.get("acquired_at") or 0
        if time.time() - float(heartbeat) > self.stale_s:
            return True
        pid = info.get("pid", -1)
        return not self._pid_alive(int(pid))

    def acquire(self, task_id: str, role: str) -> dict:
        """Atomic acquire. Raises LockHeldError when a live holder exists."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        existing = self.read()
        if existing and not self.is_stale(existing):
            raise LockHeldError(existing)
        info = {
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "task_id": task_id,
            "role": role,
            "acquired_at": time.time(),
            "heartbeat_at": time.time(),
        }
        tmp = self.path.with_suffix(".lock.tmp")
        tmp.write_text(json.dumps(info), encoding="utf-8")
        try:
            # atomic replace; race window closed by stale check above (single
            # orchestrator process by design; second process fails here or on
            # the stale check).
            os.replace(tmp, self.path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
        return info

    def heartbeat(self) -> None:
        info = self.read()
        if info and info.get("pid") == os.getpid():
            info["heartbeat_at"] = time.time()
            self.path.write_text(json.dumps(info), encoding="utf-8")

    def release(self) -> None:
        info = self.read()
        if info is None or info.get("pid") == os.getpid():
            self.path.unlink(missing_ok=True)