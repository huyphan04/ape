"""APE CLI."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ape import __version__
from ape.convlifecycle import ConversationLifecycle
from ape.intake import create_project
from ape.lockfile import LockFile
from ape.orchestrator import Orchestrator
from ape.policy import DATA_DIR, Policy, load_config, strata_api_key
from ape.store import Store
from ape.strata import StrataAdapter


def open_store(args) -> Store:
    data_dir = Path(args.data_dir) if getattr(args, "data_dir", None) else DATA_DIR
    return Store(data_dir / "ape.db")


def build_strata(args, store: Store | None = None) -> StrataAdapter:
    cfg = load_config()
    url = args.strata_url or cfg["strata_url"]
    key = args.strata_key or strata_api_key(cfg)
    return StrataAdapter(url, api_key=key)


def make_orchestrator(args) -> Orchestrator:
    store = open_store(args)
    data_dir = Path(args.data_dir) if getattr(args, "data_dir", None) else DATA_DIR
    policy = Policy(store)
    strata = build_strata(args, store)
    return Orchestrator(store, policy, strata, data_dir)


# ---------------------------------------------------------------- commands
def cmd_init(args) -> int:
    store = open_store(args)
    policy = Policy(store)
    project = create_project(store, policy, args.name, args.objective,
                             args.workspace,
                             requirements=args.req or None,
                             acceptance=args.acc or None)
    print(f"project {project['id']} created")
    print(f"  workspace: {project['workspace']}")
    print(f"  status: {project['status']}")
    print(f"  initial task: {project['initial_task']['id']} "
          f"({project['initial_task']['title']})")
    print(f"  test command: {project['test_command']}")
    for r in project["requirements"]:
        print(f"  [{r['kind']}] {r['id']}: {r['text']}")
    return 0


def cmd_run(args) -> int:
    orch = make_orchestrator(args)
    result = orch.run(args.project, max_tasks=args.max_tasks)
    print(json.dumps(result, indent=2, default=str))
    return 0


def cmd_status(args) -> int:
    store = open_store(args)
    project = store.resolve_project(args.project)
    lc = ConversationLifecycle(store)
    info = lc.recover(project["id"])
    print(f"project: {project['id']}  {project['name']}  [{project['status']}]")
    print(f"workspace: {project['workspace']}")
    print(f"task counts: {info['task_counts']}")
    print(f"inference: {info['usage']}")
    lock = LockFile(Path(args.data_dir or DATA_DIR) / "agent.lock")
    lock_info = lock.read()
    print(f"agent lock: {json.dumps(lock_info) if lock_info else 'free'}")
    conv = info["conversation"]
    print(f"conversation: {conv['id'] if conv else 'none'} "
          f"(last_seen {conv['last_seen_at'] if conv else '-'})")
    if args.verbose:
        for t in store.list_tasks(project["id"]):
            print(f"  {t['id']} [{t['status']:>10}] role={t['role']:<10} {t['title']}")
    return 0


def cmd_tasks(args) -> int:
    store = open_store(args)
    project = store.resolve_project(args.project)
    for t in store.list_tasks(project["id"]):
        deps = store.task_deps(t["id"])
        dep_s = f" deps={','.join(deps)}" if deps else ""
        print(f"{t['id']}  [{t['status']:>10}]  depth={t['depth']} role={t['role']:<10}"
              f" {t['title']}{dep_s}")
    return 0


def cmd_events(args) -> int:
    store = open_store(args)
    project = store.resolve_project(args.project)
    for ev in store.recent_events(project["id"], args.task, limit=args.limit):
        payload = json.dumps(ev["payload"], default=str)
        if len(payload) > 300:
            payload = payload[:300] + "..."
        print(f"#{ev['id']} {ev['at']} {ev['task_id'] or '-'} {ev['kind']}: {payload}")
    return 0


def cmd_policy(args) -> int:
    store = open_store(args)
    policy = Policy(store)
    project = store.resolve_project(args.project)
    if args.set:
        key, _, value = args.set.partition("=")
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = value
        policy.set_limit(project["id"], key, parsed)
        print(f"set {key}={parsed!r}")
    limits = policy.limits(project["id"])
    for k, v in sorted(limits.items()):
        print(f"{k} = {v}")
    return 0


def cmd_recover(args) -> int:
    orch = make_orchestrator(args)
    store = orch.store
    project = store.resolve_project(args.project)
    notes = orch.recover(project)
    print("recovery:")
    for n in notes or ["nothing to recover"]:
        print(f"  - {n}")
    return 0


def cmd_doctor(args) -> int:
    strata = build_strata(args)
    print(f"gateway: {strata.base_url}")
    try:
        health = strata.health()
        print(f"health: {json.dumps(health)}")
        for m in strata.models():
            print(f"model: {m['id']} status={m.get('status')} "
                  f"context={m.get('context_length')}")
        return 0
    except Exception as exc:
        print(f"UNAVAILABLE: {exc}", file=sys.stderr)
        return 1


def cmd_verify(args) -> int:
    store = open_store(args)
    orch = make_orchestrator(args)
    project = store.resolve_project(args.project)
    from ape.verify import VerificationEngine
    engine = orch.engine_for(project)
    vengine = VerificationEngine(store, engine)
    result = vengine.verify_task(project, {"id": "PROJECT", "role": "verifier",
                                           "verify_command": args.command,
                                           "title": "project"})
    print(result.summary())
    return 0 if result.passed else 1


def cmd_handoff(args) -> int:
    store = open_store(args)
    lc = ConversationLifecycle(store)
    cid = lc.handoff(args.project, args.conversation_id)
    conv = store.latest_conversation(args.project)
    print(f"conversation {cid}")
    print(json.dumps(conv["resume_payload"], indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ape",
                                     description="APE v2.0 — Autonomous Project Executor")
    parser.add_argument("--version", action="version", version=f"ape {__version__}")
    parser.add_argument("--data-dir", default=None, help="APE data directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="project intake")
    p.add_argument("--name", required=True)
    p.add_argument("--objective", required=True)
    p.add_argument("--workspace", required=True)
    p.add_argument("--req", action="append", help="requirement text (repeatable)")
    p.add_argument("--acc", action="append", help="acceptance criterion (repeatable)")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("run", help="run the orchestrator loop")
    p.add_argument("project")
    p.add_argument("--max-tasks", type=int, default=None)
    p.add_argument("--strata-url", default=None)
    p.add_argument("--strata-key", default=None)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("status", help="project status")
    p.add_argument("project")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("tasks", help="list tasks")
    p.add_argument("project")
    p.set_defaults(fn=cmd_tasks)

    p = sub.add_parser("events", help="recent events")
    p.add_argument("project")
    p.add_argument("--task", default=None)
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(fn=cmd_events)

    p = sub.add_parser("policy", help="show/set effective policy")
    p.add_argument("project")
    p.add_argument("--set", default=None, help="KEY=VALUE")
    p.set_defaults(fn=cmd_policy)

    p = sub.add_parser("recover", help="run startup recovery")
    p.add_argument("project")
    p.set_defaults(fn=cmd_recover)

    p = sub.add_parser("doctor", help="Strata gateway health check")
    p.add_argument("--strata-url", default=None)
    p.add_argument("--strata-key", default=None)
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("verify", help="project-level verification")
    p.add_argument("project")
    p.add_argument("--command", default=None)
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("handoff", help="persist conversation handoff")
    p.add_argument("project")
    p.add_argument("--conversation-id", default=None)
    p.set_defaults(fn=cmd_handoff)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())