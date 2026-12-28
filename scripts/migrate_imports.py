"""migrate_imports.py — one-shot import codemod for the ADR-011 migration.

Rewrites ape.* import sites across ape/, tests/, scripts/ to the layered
package layout (ape.domain / ape.app / ape.infra / ape.delivery). Idempotent:
imports that already carry a layer segment are left alone.
"""

from __future__ import annotations

import re
from pathlib import Path

LAYER_OF = {
    "fsm": "domain", "dag": "domain", "antirecursion": "domain",
    "roles": "domain", "policy": "domain", "ports": "domain",
    "orchestrator": "app", "agent": "app", "intake": "app",
    "control": "app", "convlifecycle": "app", "verify": "app",
    "antislop": "app", "runner": "app",
    "store": "infra", "db": "infra", "strata": "infra",
    "execeng": "infra", "lockfile": "infra",
    "server": "delivery", "cli": "delivery", "client": "delivery",
}

_MODULES = "|".join(sorted(LAYER_OF, key=len, reverse=True))

RE_POJO = re.compile(
    r"from ape\.(%s)( as \w+)? import " % _MODULES)

RE_MULTI = re.compile(r"from ape import ([\w, ]+)")
RE_ALIAS = re.compile(r"from ape import (\w+) as (\w+)")


def rewrite(src: str) -> str:
    def pojo(m):
        mod, alias = m.group(1), m.group(2)
        head = "from ape.%s.%s" % (LAYER_OF[mod], mod)
        if alias:
            return head + " " + alias + " import "
        return head + " import "

    src = RE_POJO.sub(pojo, src)

    def multi(m):
        names = [n.strip() for n in m.group(1).split(",") if n.strip()]
        if names and all(n in LAYER_OF for n in names):
            grouped: dict[str, list[str]] = {}
            for n in names:
                grouped.setdefault(LAYER_OF[n], []).append(n)
            return "\n".join(
                "from ape.%s import %s" % (layer, ", ".join(sorted(mods)))
                for layer, mods in grouped.items())
        return m.group(0)

    src = RE_MULTI.sub(multi, src)
    src = RE_ALIAS.sub(
        lambda m: ("from ape.%s import %s as %s"
                   % (LAYER_OF[m.group(1)], m.group(1), m.group(2)))
        if m.group(1) in LAYER_OF else m.group(0),
        src)
    return src


def main() -> int:
    changed = 0
    for root in (Path("ape"), Path("tests"), Path("scripts")):
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in str(path):
                continue
            src = path.read_text(encoding="utf-8")
            new = rewrite(src)
            if new != src:
                path.write_text(new, encoding="utf-8")
                changed += 1
    print("rewrote %d files" % changed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
