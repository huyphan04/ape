"""APE CLI."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from ape import __version__
from ape.delivery.client import ApiClient, ApiError
from ape.app.convlifecycle import ConversationLifecycle
from ape.app.intake import create_project
from ape.infra.execeng import ExecutionEngine
from ape.infra.lockfile import LockFile
from ape.app.orchestrator import Orchestrator
from ape.domain.policy import DATA_DIR, Policy, load_config, strata_api_key
from ape.infra.store import Store
from ape.infra.strata import StrataAdapter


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
    return Orchestrator(store, policy, strata, data_dir,
                        make_engine=ExecutionEngine, make_lock=LockFile)


def api_client(args) -> ApiClient:
    url = args.api_url or load_config()["ape_server_url"]
    data_dir = Path(args.data_dir) if getattr(args, "data_dir", None) else DATA_DIR
    return ApiClient(url, token=args.api_token or "", data_dir=data_dir)


# ---------------------------------------------------------------- commands
def cmd_init(args) -> int:
    store = open_store(args)
    policy = Policy(store)
    project = create_project(store, policy, args.name, args.objective,
                             args.workspace,
                             requirements=args.req or None,
                             acceptance=args.acc or None,
                             make_engine=ExecutionEngine)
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
    if not getattr(args, "project", None):
        return cmd_service_status(args)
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
    from ape.app.verify import VerificationEngine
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


# ---------------------------------------------------- client-mode commands
def cmd_service_status(args) -> int:
    client = api_client(args)
    status, payload = client.health()
    if status != 200:
        print(f"service: UNREACHABLE ({client.url}) HTTP {status}",
              file=sys.stderr)
        return 1
    print(f"service: ok  version={payload.get('version')}")
    print(f"active execution: {payload.get('execution_active') or '-'}")
    print(f"data dir: {payload.get('data_dir')}")
    return 0


def cmd_serve(args) -> int:
    from ape.delivery.server import ApeServer
    data_dir = Path(args.data_dir) if args.data_dir else DATA_DIR
    server = ApeServer(data_dir, host=args.host, port=args.port)
    notes = server.serve()
    print(f"APE backend listening on {server.url}")
    for n in notes:
        print(f"startup recovery: {n}")
    print(f"token file: {data_dir / 'server.token'}")
    print(f"token: {server.token}")
    sys.stdout.flush()
    try:
        while getattr(server, "_http_thread", None) and \
                server._http_thread.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        print("stopping...")
    finally:
        server.stop()
    return 0


def cmd_token(args) -> int:
    data_dir = Path(args.data_dir) if args.data_dir else DATA_DIR
    path = data_dir / "server.token"
    if not path.exists():
        print(f"no token file at {path}", file=sys.stderr)
        return 1
    print(path.read_text(encoding="utf-8").strip())
    return 0


def cmd_project_create(args) -> int:
    client = api_client(args)
    status, payload = client.create_project(
        args.name, args.objective, args.workspace,
        requirements=args.req or [], acceptance=args.acc or [])
    if status not in (200, 201):
        print(f"create failed HTTP {status}: {json.dumps(payload, default=str)[:300]}",
              file=sys.stderr)
        return 1
    print(f"project {payload['id']} created")
    print(f"  workspace: {payload['workspace']}")
    print(f"  status: {payload['status']}")
    return 0


def cmd_project_list(args) -> int:
    client = api_client(args)
    status, payload = client.projects()
    if status != 200:
        print(f"list failed HTTP {status}", file=sys.stderr)
        return 1
    for p in payload["projects"]:
        counts = p.get("counts", {})
        by = counts.get("by_status", {})
        summary = " ".join(f"{k}={v}" for k, v in sorted(by.items()))
        print(f"{p['id']}  {p['name']:<24} [{p['status']:<9}] "
              f"tasks={counts.get('total', 0)} {summary}")
    return 0


def cmd_project_status(args) -> int:
    client = api_client(args)
    status, payload = client.project(args.project)
    if status != 200:
        print(f"project not found HTTP {status}", file=sys.stderr)
        return 1
    p = payload["project"]
    ctrl = payload["control"]
    print(f"project: {p['id']}  {p['name']}  [{p['status']}]")
    print(f"workspace: {p['workspace']}")
    print(f"task counts: {payload['task_counts']}")
    print(f"inference: {payload['usage']}")
    print(f"control: desired={ctrl['desired_state']} generation={ctrl['generation']}")
    print(f"active execution: {payload['active_execution']}")
    lc = payload.get("last_checkpoint")
    print(f"last checkpoint: {lc['git_commit'] if lc else '-'} "
          f"({lc['reason'] if lc else '-'})")
    return 0


def cmd_project_control(args) -> int:
    client = api_client(args)
    status, payload = client.control(args.project, args.command,
                                       reason=args.reason or "")
    if status != 200:
        print(f"{args.command} failed HTTP {status}: "
              f"{json.dumps(payload, default=str)[:300]}", file=sys.stderr)
        return 1
    print(f"{args.command} accepted (generation {payload['control']['generation']})")
    print(f"active execution: {payload['active_execution'] or '-'}")
    return 0


def cmd_logs(args) -> int:
    client = api_client(args)
    status, payload = client.events(args.project, after=args.after,
                                      limit=args.limit, task=args.task)
    if status != 200:
        print(f"logs failed HTTP {status}", file=sys.stderr)
        return 1
    for ev in payload["events"]:
        p = json.dumps(ev["payload"], default=str)
        if len(p) > 300:
            p = p[:300] + "..."
        print(f"#{ev['id']} {ev['at']} {ev['task_id'] or '-'} {ev['kind']}: {p}")
    return 0


def cmd_inference_health(args) -> int:
    client = api_client(args)
    status, payload = client.health(strata=True)
    if status != 200:
        print(f"health failed HTTP {status}", file=sys.stderr)
        return 1
    print(json.dumps(payload, indent=2, default=str))
    strata = payload.get("strata") or {}
    return 0 if strata.get("available", True) is not False else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ape",
                                     description="APE v2.1 — Autonomous Project Executor")
    parser.add_argument("--version", action="version", version=f"ape {__version__}")
    parser.add_argument("--data-dir", default=None, help="APE data directory")
    parser.add_argument("--api-url", default=None,
                        help="Backend API URL for client-mode commands "
                             "(default: config ape_server_url)")
    parser.add_argument("--api-token", default=None,
                        help="Backend API token (default: APE_TOKEN env or "
                             "<data-dir>/server.token)")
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

    p = sub.add_parser("status", help="service status (no arg) or project status")
    p.add_argument("project", nargs="?", default=None)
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

    # ------------------------------------------------------------ v2.1 API
    p = sub.add_parser("serve", help="run the APE Backend service")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8420)
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("token", help="print the Backend API token")
    p.set_defaults(fn=cmd_token)

    pgroup = sub.add_parser("project", help="project operations via the Backend API")
    psub = pgroup.add_subparsers(dest="project_cmd", required=True)
    p = psub.add_parser("create", help="create a project through the API")
    p.add_argument("--name", required=True)
    p.add_argument("--objective", required=True)
    p.add_argument("--workspace", required=True)
    p.add_argument("--req", action="append", help="requirement text (repeatable)")
    p.add_argument("--acc", action="append", help="acceptance criterion (repeatable)")
    p.set_defaults(fn=cmd_project_create)
    p = psub.add_parser("list", help="list projects")
    p.set_defaults(fn=cmd_project_list)
    p = psub.add_parser("status", help="project detail via the API")
    p.add_argument("project")
    p.set_defaults(fn=cmd_project_status)
    for name in ("start", "pause", "resume", "stop"):
        p = psub.add_parser(name, help=f"{name} a project execution")
        p.add_argument("project")
        p.add_argument("--reason", default="")
        p.set_defaults(fn=cmd_project_control, command=name)
    p = psub.add_parser("logs", help="event log via the API")
    p.add_argument("project")
    p.add_argument("--task", default=None)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--after", type=int, default=0)
    p.set_defaults(fn=cmd_logs)

    p = sub.add_parser("logs", help="event log via the API")
    p.add_argument("project")
    p.add_argument("--task", default=None)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--after", type=int, default=0)
    p.set_defaults(fn=cmd_logs)

    pinf = sub.add_parser("inference", help="inference/gateway health")
    pinf_sub = pinf.add_subparsers(dest="inference_cmd", required=True)
    pinf_sub.add_parser("health", help="gateway health through the Backend")
    pinf.set_defaults(fn=cmd_inference_health)

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except ApiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
