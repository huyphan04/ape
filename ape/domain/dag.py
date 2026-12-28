"""DAG task graph: cycle detection, depth/task caps, measurable outcomes (mission §4.2)."""

from __future__ import annotations


class DagError(Exception):
    pass


def build_graph(tasks: list[dict], deps: dict[str, list[str]]) -> dict[str, list[str]]:
    """deps: task_id -> [depends_on]. Returns adjacency (task -> its dependents)."""
    graph: dict[str, list[str]] = {t["id"]: [] for t in tasks}
    for task_id, parents in deps.items():
        for dep in parents:
            if dep in graph:
                graph[dep].append(task_id)
    return graph


def find_cycle(tasks: list[dict], deps: dict[str, list[str]]) -> list[str] | None:
    """Return a cycle as an ordered node list, or None. Iterative DFS."""
    children = build_graph(tasks, deps)
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {t["id"]: WHITE for t in tasks}
    stack_trace: list[str] = []

    def visit(node: str) -> list[str] | None:
        color[node] = GRAY
        stack_trace.append(node)
        for child in children.get(node, []):
            if child not in color:
                continue
            if color[child] == GRAY:
                idx = stack_trace.index(child)
                return stack_trace[idx:] + [child]
            if color[child] == WHITE:
                found = visit(child)
                if found:
                    return found
        stack_trace.pop()
        color[node] = BLACK
        return None

    for t in tasks:
        if color[t["id"]] == WHITE:
            found = visit(t["id"])
            if found:
                return found
    return None


def validate_dag(tasks: list[dict], deps: dict[str, list[str]],
                 max_depth: int, max_tasks: int) -> list[str]:
    """All structural violations. Empty list = valid DAG."""
    errors: list[str] = []
    ids = {t["id"] for t in tasks}

    if len(tasks) > max_tasks:
        errors.append(f"task count {len(tasks)} exceeds max_tasks {max_tasks}")

    for t in tasks:
        if not (t.get("expected_outcome") or "").strip():
            errors.append(f"task {t['id']} has no measurable expected_outcome")
        if t.get("depth", 0) > max_depth:
            errors.append(f"task {t['id']} depth {t['depth']} exceeds max_depth {max_depth}")

    for task_id, parents in deps.items():
        if task_id not in ids:
            errors.append(f"dep edge from unknown task {task_id}")
            continue
        for dep in parents:
            if dep == task_id:
                errors.append(f"task {task_id} depends on itself")
            elif dep not in ids:
                errors.append(f"task {task_id} depends on unknown task {dep}")

    cycle = find_cycle(tasks, deps)
    if cycle:
        errors.append("dependency cycle: " + " -> ".join(cycle))
    return errors


def topo_order(tasks: list[dict], deps: dict[str, list[str]]) -> list[str]:
    """Kahn's algorithm; raises DagError on cycle."""
    children = build_graph(tasks, deps)
    indegree = {t["id"]: len(deps.get(t["id"], [])) for t in tasks}
    queue = sorted([tid for tid, d in indegree.items() if d == 0])
    order: list[str] = []
    while queue:
        node = queue.pop(0)
        order.append(node)
        for child in sorted(children.get(node, [])):
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)
        queue.sort()
    if len(order) != len(tasks):
        raise DagError("cycle detected during topological sort")
    return order


def max_reachable_depth(tasks: list[dict], deps: dict[str, list[str]]) -> int:
    """Deepest parent-chain length (0 = no parents)."""
    result = 0
    for t in tasks:
        stack = [(t["id"], 0)]
        while stack:
            node, d = stack.pop()
            result = max(result, d)
            for p in deps.get(node, []):
                stack.append((p, d + 1))
    return result