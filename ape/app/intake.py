"""Project Intake (mission §3.1): objective in, persistent project record +
initial task graph out. Deterministic inspection; nothing destructive.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from ape.domain.policy import Policy
from ape.domain.ports import ExecutionBackend, ProjectStore

TOOLCHAIN_MARKERS = {
    "go": "go.mod",
    "python": "pyproject.toml",
    "node": "package.json",
    "rust": "Cargo.toml",
}


def detect_toolchain(workspace: Path) -> list[str]:
    found = []
    for name, marker in TOOLCHAIN_MARKERS.items():
        if (workspace / marker).exists():
            found.append(name)
    if not found and any(workspace.rglob("*.py")):
        found.append("python")
    return found


def detect_test_command(workspace: Path, toolchain: list[str]) -> str | None:
    if "go" in toolchain and (workspace / "go.mod").exists():
        return "go test ./..."
    if "node" in toolchain:
        return "npm test"
    if "python" in toolchain:
        if list(workspace.rglob("test_*.py")) or list(workspace.rglob("*_test.py")):
            return "python -m unittest discover -s tests -v"
        if list(workspace.rglob("tests")):
            return "python -m unittest discover -s tests -v"
    return None


def create_project(store: ProjectStore, policy: Policy, name: str,
                   objective: str, workspace: str,
                   requirements: list[str] | None = None,
                   acceptance: list[str] | None = None,
                   make_engine: Callable[..., ExecutionBackend] | None = None) -> dict:
    ws = Path(workspace).resolve()
    if not ws.is_dir():
        raise FileNotFoundError(f"workspace not found: {ws}")

    project = store.create_project(name, objective, str(ws))
    pid = project["id"]

    # policy snapshot for this project (persisted effective policy)
    limits = policy.limits(pid)
    store.snapshot_policy(pid, limits)

    # git baseline: init if needed, initial commit if empty
    engine = make_engine(ws) if make_engine else None
    if engine is not None and not (ws / ".git").exists():
        engine.git("init", timeout_s=30)
        engine.git("config user.email \"ape@local\"", timeout_s=30)
        engine.git("config user.name \"APE\"", timeout_s=30)
    toolchain = detect_toolchain(ws)
    files = sorted(p.name for p in ws.iterdir() if p.is_file())
    store.add_event(pid, None, "intake", {
        "workspace": str(ws), "toolchain": toolchain,
        "top_level_files": files[:50],
        "git_head": engine.head_commit() if engine else None})

    # requirements + acceptance criteria
    reqs = requirements or [f"Project objective: {objective}"]
    accs = acceptance or [
        "Project builds with its declared toolchain",
        "Declared automated test command passes",
        "README documents the actual implementation (no unverified claims)",
    ]
    rid_map: dict[str, str] = {}
    for text in reqs:
        r = store.add_requirement(pid, text, kind="requirement")
        rid_map[text] = r["id"]
    acc_ids = []
    for text in accs:
        r = store.add_requirement(pid, text, kind="acceptance")
        acc_ids.append(r["id"])

    # initial task graph: one architect task that analyzes and decomposes
    test_cmd = detect_test_command(ws, toolchain)
    architect = store.add_task(
        pid, "Analyze project and produce task decomposition", "architect",
        description=(f"Inspect the repository at {ws}, identify requirements, "
                     f"constraints, and dependencies. Define architecture and "
                     f"acceptance criteria. Decompose the project objective into "
                     f"tasks with measurable expected outcomes."),
        expected_outcome="A validated task DAG covering the objective, with "
                         "architecture decisions recorded as events",
        requirement_id=rid_map.get(reqs[0]),
        test_command=test_cmd)
    store.add_event(pid, architect["id"], "intake_task", {"toolchain": toolchain})
    store.set_project_status(pid, "active")

    project = store.get_project(pid)
    project["requirements"] = store.list_requirements(pid)
    project["initial_task"] = architect
    project["test_command"] = test_cmd
    return project