"""Debug scenario 3: cycle decompose flow."""
import sys, tempfile, json
from pathlib import Path
sys.path.insert(0, r"E:\job\ape")
sys.path.insert(0, r"E:\job\ape\tests")
from helpers import FakeStrataServer, make_env, make_orchestrator, project_with_policy

tmp = Path(tempfile.mkdtemp())
server = FakeStrataServer().start()
env = make_env(tmp, workspace_files={"README.md": "# p\n"})
orch = make_orchestrator(env, server)
project = project_with_policy(orch, "pilot", "objective", env["workspace"])
pid = project["id"]
store = env["store"]
server.queue(
    {"action": "decompose", "tasks": [
        {"title": "A", "role": "developer", "expected_outcome": "a", "depends_on": ["B"]},
        {"title": "B", "role": "developer", "expected_outcome": "b", "depends_on": ["A"]},
    ]},
    {"action": "decompose", "tasks": [
        {"title": "A", "role": "developer", "expected_outcome": "a"},
        {"title": "B", "role": "developer", "expected_outcome": "b", "depends_on": ["A"]},
    ]},
    {"action": "claim_complete", "summary": "decomposed"},
    {"action": "claim_complete", "summary": "A done"},
    {"action": "claim_complete", "summary": "B done"},
)
result = orch.run(pid)
print("RESULT:", json.dumps(result, default=str))
print("RESPONSES LEFT:", len(server.responses))
for t in store.list_tasks(pid):
    print(f"\n== {t['id']} seq={t['seq']} [{t['status']}] {t['title']} role={t['role']} depth={t['depth']}")
    print("   deps:", store.task_deps(t["id"]))
    for tr in store.transitions(t["id"]):
        print(f"   {tr['from_state']} -> {tr['to_state']}: {tr['reason'][:90]}")
store.close()
server.stop()