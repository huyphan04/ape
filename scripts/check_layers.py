"""check_layers.py — enforce the ape package dependency rules (ADR-011).

Rules (docs/layered-structure.md section 3):
  domain   -> domain only
  app      -> app + domain (+ ports)
  infra    -> infra + domain (+ ports)
  delivery -> anything

Usage:
  python scripts/check_layers.py            # check the repo's ape/ package
  python scripts/check_layers.py --ape-dir DIR

Exit 0 clean; exit 1 with one line per violation. Stdlib only (ADR-002).
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

LAYERS: dict[str, str] = {
    # domain — rules, entities, ports
    "fsm": "domain",
    "dag": "domain",
    "antirecursion": "domain",
    "roles": "domain",
    "policy": "domain",
    "ports": "domain",
    # app — use cases
    "orchestrator": "app",
    "agent": "app",
    "intake": "app",
    "control": "app",
    "convlifecycle": "app",
    "verify": "app",
    "antislop": "app",
    "runner": "app",
    # infra — adapters implementing ports
    "store": "infra",
    "db": "infra",
    "strata": "infra",
    "execeng": "infra",
    "lockfile": "infra",
    "envfile": "infra",
    # delivery — transports and entry points
    "server": "delivery",
    "cli": "delivery",
    "client": "delivery",
}

ALLOWED: dict[str, set[str]] = {
    "domain": {"domain"},
    "app": {"app", "domain"},
    "infra": {"infra", "domain"},
    "delivery": {"delivery", "app", "domain", "infra"},
}

ENTRY_POINTS = {"__init__", "__main__"}


def classify(name: str) -> str:
    if name in ENTRY_POINTS:
        return "delivery"
    return LAYERS.get(name, "unknown")


def ape_import_targets(node: ast.AST) -> list[tuple[int, str]]:
    """Return (lineno, target_module) for every ape.* import on this node."""
    out: list[tuple[int, str]] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            segs = alias.name.split(".")
            if segs[0] == "ape":
                out.append((node.lineno, segs[1] if len(segs) > 1 else "__init__"))
    elif isinstance(node, ast.ImportFrom):
        segs = (node.module or "").split(".")
        if segs[0] == "ape":
            if len(segs) > 1:
                if segs[1] in ("domain", "app", "infra", "delivery"):
                    if len(segs) > 2:
                        out.append((node.lineno, segs[2]))
                    else:
                        # from ape.domain import dag: the module is an alias
                        for alias in node.names:
                            out.append((node.lineno, alias.name))
                else:
                    out.append((node.lineno, segs[1]))
            else:
                # from ape.domain import dag: resolve each imported name that is a module
                for alias in node.names:
                    if classify(alias.name) != "unknown":
                        out.append((node.lineno, alias.name))
    return out


def check(ape_dir: Path) -> list[str]:
    problems: list[str] = []
    for path in sorted(ape_dir.rglob("*.py")):
        rel = path.relative_to(ape_dir)
        mod = path.stem
        if mod in ENTRY_POINTS:
            continue
        src = classify(mod)
        if src == "unknown":
            problems.append(f"{rel}: unclassified module '{mod}' — add it to LAYERS")
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, target in [
            t for node in ast.walk(tree) for t in ape_import_targets(node)
        ]:
            tgt = classify(target)
            if tgt == "unknown":
                problems.append(
                    f"{rel}:{lineno}: '{mod}' ({src}) imports unknown module '{target}'"
                )
                continue
            if tgt not in ALLOWED[src]:
                allowed = ", ".join(sorted(ALLOWED[src]))
                problems.append(
                    f"{rel}:{lineno}: {src} '{mod}' imports {tgt} '{target}' "
                    f"(rule: {src} may import {allowed})"
                )
    return problems


def main(argv: list[str]) -> int:
    ape_dir = Path(__file__).resolve().parent.parent / "ape"
    args = argv[1:]
    if len(args) == 2 and args[0] == "--ape-dir":
        ape_dir = Path(args[1])
    problems = check(ape_dir)
    header = f"ape layer check — {ape_dir}"
    print(header)
    print("-" * len(header))
    if not problems:
        print("clean: all ape imports satisfy R1-R4")
        return 0
    for line in problems:
        print(line)
    print(f"\n{len(problems)} violation(s)")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
