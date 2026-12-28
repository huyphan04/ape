"""Anti-Slop Engine (mission §5): quality gate run before completion.

Deterministic inspection of the task's git diff: unused/junk files, undeclared
dependencies, duplicated blocks, hardcoded secrets, TODO placeholders, fake or
skipped tests, unrelated modifications, traceability.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

SECRET_PATTERNS = [
    re.compile(r"(api[_-]?key|secret|password|token)\s*[:=]\s*[\"'][A-Za-z0-9_\-]{16,}[\"']", re.I),
    re.compile(r"sk-[A-Za-z0-9\-_]{20,}"),
    re.compile(r"-----BEGIN (RSA |EC )?PRIVATE KEY-----"),
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
]

TODO_PATTERNS = [
    re.compile(r"\b(TODO|FIXME|XXX|HACK)\b[:\s]"),
]

FAKE_TEST_PATTERNS = [
    re.compile(r"\bt\.Skip\b|\bskipTest\b|\bskipped\b", re.I),
    re.compile(r"@pytest\.mark\.skip|\bunittest\.skip\b"),
]

JUNK_SUFFIXES = {".bak", ".orig", ".rej", ".tmp", ".swp", ".pyc"}
JUNK_NAME_RE = re.compile(r"(^scratch|~$|\.copy\d*$|copilot|new_text|old_text)", re.I)

IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+([A-Za-z0-9_.]+)", re.M)
GO_IMPORT_RE = re.compile(r'"([a-z0-9\-\.]+\.[a-z]+/[^"]+)"')
KNOWN_STDLIB_PY = {
    "abc", "argparse", "ast", "collections", "contextlib", "copy", "dataclasses",
    "datetime", "enum", "functools", "glob", "hashlib", "io", "json", "logging",
    "os", "pathlib", "platform", "re", "shlex", "shutil", "signal", "socket",
    "sqlite3", "string", "subprocess", "tempfile", "textwrap", "threading",
    "time", "traceback", "types", "typing", "unittest", "urllib", "uuid", "warnings",
}

CODE_SUFFIXES = {".py", ".go", ".js", ".ts", ".ps1", ".sh", ".rs", ".c", ".h"}


@dataclass
class Finding:
    severity: str  # error | warning | info
    check: str
    detail: str

    def as_dict(self) -> dict:
        return {"severity": self.severity, "check": self.check, "detail": self.detail}


@dataclass
class QualityReport:
    findings: list[Finding] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    diff_stat: str = ""

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    @property
    def passed(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict:
        return {
            "passed": self.passed,
            "changed_files": self.changed_files,
            "diff_stat": self.diff_stat,
            "findings": [f.as_dict() for f in self.findings],
        }


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _check_undeclared_deps(report: QualityReport, workspace: Path,
                           changed: list[str]) -> None:
    """Python/Go files importing modules absent from the declared manifest."""
    has_go_mod = (workspace / "go.mod").exists()
    has_requirements = any((workspace / n).exists()
                           for n in ("requirements.txt", "pyproject.toml", "setup.py"))
    if has_go_mod:
        gomod = _read(workspace / "go.mod")
        for rel in changed:
            p = workspace / rel
            if p.suffix != ".go" or not p.exists():
                continue
            for imp in GO_IMPORT_RE.findall(_read(p)):
                root = "/".join(imp.split("/")[: 3 if imp.count("/") >= 2 else 2])
                if root not in gomod and not imp.startswith(("bytes", "encoding", "fmt", "net", "os", "io", "strings", "time", "context", "sync", "log", "errors", "strconv", "sort", "path", "testing", "crypto", "database", "mime", "html", "embed", "math", "bufio", "compress", "hash")):
                    # crude: module path must appear in go.mod require block
                    if imp.split("/")[0] not in gomod:
                        report.findings.append(Finding(
                            "warning", "undeclared_dependency",
                            f"{rel} imports {imp} not found in go.mod"))
    if not has_go_mod and not has_requirements:
        for rel in changed:
            p = workspace / rel
            if p.suffix != ".py" or not p.exists():
                continue
            for imp in IMPORT_RE.findall(_read(p)):
                root = imp.split(".")[0]
                if root not in KNOWN_STDLIB_PY and not (workspace / f"{root}.py").exists():
                    report.findings.append(Finding(
                        "warning", "undeclared_dependency",
                        f"{rel} imports '{root}' with no dependency manifest"))


def _check_duplicates(report: QualityReport, workspace: Path,
                      changed: list[str]) -> None:
    """Exact duplicate non-trivial line blocks across changed code files."""
    blocks: dict[str, str] = {}
    for rel in changed:
        p = workspace / rel
        if p.suffix not in CODE_SUFFIXES or not p.exists():
            continue
        lines = [l.rstrip() for l in _read(p).splitlines()]
        window: list[str] = []
        for line in lines:
            if line.strip():
                window.append(line)
            else:
                window = []
                continue
            if len(window) == 8:
                key = "\n".join(window)
                if key in blocks and blocks[key] != rel:
                    report.findings.append(Finding(
                        "warning", "duplicate_code",
                        f"8-line block in {rel} also in {blocks[key]}"))
                blocks.setdefault(key, rel)
                window.pop(0)


def quality_gate(workspace: Path, changed_files: list[str],
                 diff_stat: str = "", task: dict | None = None) -> QualityReport:
    """Run all deterministic slop checks over the changed files."""
    report = QualityReport(changed_files=list(changed_files), diff_stat=diff_stat)
    workspace = Path(workspace)
    changed = [f for f in changed_files if not f.endswith("/")]

    for rel in changed:
        p = workspace / rel
        # junk files
        if p.suffix in JUNK_SUFFIXES or JUNK_NAME_RE.search(Path(rel).name):
            report.findings.append(Finding(
                "error", "junk_file", f"changed file looks like junk: {rel}"))
            continue
        if not p.is_file():
            continue
        text = _read(p)
        # secrets
        for pat in SECRET_PATTERNS:
            m = pat.search(text)
            if m:
                report.findings.append(Finding(
                    "error", "hardcoded_secret",
                    f"{rel}: possible secret near {m.group(0)[:40]!r}"))
                break
        # TODO placeholders in non-test code
        is_test = "test" in Path(rel).name.lower()
        if not is_test:
            for pat in TODO_PATTERNS:
                m = pat.search(text)
                if m:
                    report.findings.append(Finding(
                        "warning", "todo_placeholder",
                        f"{rel}: {m.group(0).strip()!r} placeholder found"))
                    break
        # fake/skipped tests
        if is_test:
            for pat in FAKE_TEST_PATTERNS:
                m = pat.search(text)
                if m:
                    report.findings.append(Finding(
                        "warning", "skipped_test",
                        f"{rel}: skip marker {m.group(0)!r}"))
                    break
            if re.search(r"def test|func Test|@Test|\bit\(|\btest\(", text) is None \
                    and "test" in Path(rel).name.lower():
                report.findings.append(Finding(
                    "warning", "fake_test",
                    f"{rel}: test-named file with no test function"))

    _check_undeclared_deps(report, workspace, changed)
    _check_duplicates(report, workspace, changed)

    # traceability
    if task is not None:
        if not (task.get("requirement_id") or "").strip():
            report.findings.append(Finding(
                "info", "traceability",
                f"task {task['id']} has no requirement mapping — review before acceptance"))
        if not (task.get("expected_outcome") or "").strip():
            report.findings.append(Finding(
                "error", "traceability",
                f"task {task['id']} has no measurable expected outcome"))
    return report