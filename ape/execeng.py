"""Execution Engine (mission §3.5): shell, files, git — inside a workspace jail.

Every operation is traceable to a task id. Destructive patterns are recorded.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

OUTPUT_LIMIT = 20_000  # chars of stdout/stderr kept per command

DESTRUCTIVE_PATTERNS = [
    re.compile(r"\brm\s+-[rRf]", re.I),
    re.compile(r"\bdel\s+/", re.I),
    re.compile(r"\brd\s+/(s|q)", re.I),
    re.compile(r"\bgit\s+.*\breset\s+--hard", re.I),
    re.compile(r"\bgit\s+.*\bclean\s+-[a-z]*f", re.I),
    re.compile(r"\bgit\s+.*\bcheckout\s+--\s", re.I),
    re.compile(r"\bRemove-Item\b.*-Recurse", re.I),
    re.compile(r"\bmkfs\b|\bdd\s+if=", re.I),
]


class WorkspaceEscape(Exception):
    pass


@dataclass
class CommandResult:
    command: str
    cwd: str
    exit_code: int
    duration_s: float
    stdout: str
    stderr: str
    timed_out: bool = False
    destructive: bool = False
    changed_files: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass
class FileOp:
    path: str
    kind: str  # read | write
    size: int
    sha1: str


def _tail(text: str, limit: int = OUTPUT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return f"\n... [truncated {len(text) - limit} chars] ...\n" + text[-limit:]


class ExecutionEngine:
    def __init__(self, workspace: Path | str, recorder=None):
        self.workspace = Path(workspace).resolve()
        self.recorder = recorder  # callable(kind, task_id, payload) -> None

    # ----------------------------------------------------------------- jail
    def resolve(self, path: str) -> Path:
        p = Path(path)
        resolved = (p if p.is_absolute() else self.workspace / p).resolve()
        try:
            resolved.relative_to(self.workspace)
        except ValueError:
            raise WorkspaceEscape(
                f"path escapes workspace: {path} -> {resolved}")
        return resolved

    def _record(self, kind: str, task_id: str | None, payload: dict) -> None:
        if self.recorder:
            self.recorder(kind, task_id, payload)

    # -------------------------------------------------------------- shell
    def run(self, command: str, task_id: str | None = None,
            timeout_s: float = 900.0, cwd: Path | str | None = None,
            internal: bool = False) -> CommandResult:
        workdir = Path(cwd).resolve() if cwd else self.workspace
        try:
            workdir.relative_to(self.workspace)
        except ValueError:
            raise WorkspaceEscape(f"cwd escapes workspace: {workdir}")
        destructive = any(p.search(command) for p in DESTRUCTIVE_PATTERNS)
        start = time.monotonic()
        timed_out = False
        try:
            proc = subprocess.run(
                command, shell=True, cwd=str(workdir),
                capture_output=True, text=True, timeout=timeout_s,
                encoding="utf-8", errors="replace")
            exit_code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = -1
            stdout = (exc.stdout or b"").decode("utf-8", errors="replace") \
                if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = (exc.stderr or b"").decode("utf-8", errors="replace") \
                if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        duration = time.monotonic() - start
        changed = self.changed_files()
        result = CommandResult(
            command=command, cwd=str(workdir), exit_code=exit_code,
            duration_s=round(duration, 3), stdout=_tail(stdout), stderr=_tail(stderr),
            timed_out=timed_out, destructive=destructive, changed_files=changed)
        self._record("command", task_id, {
            "command": command, "cwd": str(workdir), "exit_code": exit_code,
            "duration_s": result.duration_s, "timed_out": timed_out,
            "destructive": destructive, "changed_files": changed,
            "internal": internal,
            "stdout_tail": result.stdout[-2000:], "stderr_tail": result.stderr[-2000:],
        })
        return result

    # --------------------------------------------------------------- files
    def read_file(self, path: str, task_id: str | None = None) -> str:
        resolved = self.resolve(path)
        content = resolved.read_text(encoding="utf-8", errors="replace")
        self._record("file_read", task_id, {
            "path": str(resolved), "size": len(content),
            "sha1": hashlib.sha1(content.encode()).hexdigest()})
        return content

    def write_file(self, path: str, content: str,
                   task_id: str | None = None) -> FileOp:
        resolved = self.resolve(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(content, encoding="utf-8")
        op = FileOp(path=str(resolved), kind="write", size=len(content),
                    sha1=hashlib.sha1(content.encode()).hexdigest())
        self._record("file_write", task_id, {"path": op.path, "size": op.size,
                                             "sha1": op.sha1})
        return op

    def exists(self, path: str) -> bool:
        return self.resolve(path).exists()

    # ---------------------------------------------------------------- git
    def git(self, args: str, task_id: str | None = None,
            timeout_s: float = 120.0, internal: bool = False) -> CommandResult:
        result = self.run(f"git {args}", task_id=task_id, timeout_s=timeout_s,
                          internal=internal)
        self._record("git", task_id, {"args": args, "exit_code": result.exit_code})
        return result

    def head_commit(self) -> str | None:
        try:
            proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(self.workspace),
                                  capture_output=True, text=True, timeout=15)
            if proc.returncode == 0:
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    def status_porcelain(self) -> str:
        try:
            proc = subprocess.run(["git", "status", "--porcelain"],
                                  cwd=str(self.workspace), capture_output=True,
                                  text=True, timeout=15)
            return proc.stdout if proc.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def changed_files(self) -> list[str]:
        out = []
        for line in self.status_porcelain().splitlines():
            line = line.strip()
            if line:
                out.append(line[3:].strip('"'))
        return out

    def diff_hash(self) -> str:
        """Stable hash of working-tree state (status + diff vs HEAD)."""
        status = self.status_porcelain()
        try:
            proc = subprocess.run(["git", "diff", "HEAD"], cwd=str(self.workspace),
                                  capture_output=True, text=True, timeout=30)
            diff = proc.stdout if proc.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            diff = ""
        return hashlib.sha1((status + "\n" + diff).encode("utf-8", errors="replace")).hexdigest()[:16]

    def commit_all(self, message: str, task_id: str | None = None,
                   internal: bool = False) -> str | None:
        self.git("add -A", task_id=task_id, internal=internal)
        result = self.git(f'commit -m "{message}" --allow-empty', task_id=task_id,
                          internal=internal)
        if result.ok:
            return self.head_commit()
        return None
