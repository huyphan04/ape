"""Debug scenario 6: dump events/transitions after a run."""
import sys, tempfile, json
from pathlib import Path
sys.path.insert(0, r"E:\job\ape")
sys.path.insert(0, r"E:\job\ape\tests")
from helpers import FakeStrataServer, make_env, make_orchestrator, project_with_policy

tmp = Path(tempfile.mkdtemp())
server = FakeStrataServer().start()
env = make_env(tmp, workspace_files={
    "README.md": "# p\n",
    "test_fail.py": ("import unittest\nclass T(unittest.TestCase):\n"
                     "    def test_x(self):\n        self.assertEqual(1, 2)\n"),
})
orch = make_orchestrator(env, server, max_model_calls_per_task=4)
project = project_with_policy(orch, "pilot", "objective", env["workspace"],
                              max_model_calls_per_task=4)
pid = project["id"]
store = env["store"]
t = store.list_tasks(pid)[0]
store.update_task(t["id"], test_command="python -m unittest test_fail -v")
server.queue(
    {"action": "claim_complete", "summary": "done (attempt 1)"},
    {"action": "claim_complete", "summary": "done (attempt 2)"},
)
result = orch.run(pid)
print("RESULT:", json.dumps(result, default=str))
task = store.list_tasks(pid)[0]
print("FINAL STATUS:", task["status"])
print("\nTRANSITIONS:")
for tr in store.transitions(task["id"]):
    print(f"  {tr['from_state']} -> {tr['to_state']}: {tr['reason'][:120]}")
print("\nEVENTS (kind: summary):")
for ev in store.recent_events(pid, task["id"], limit=200):
    p = json.dumps(ev["payload"], default=str)
    print(f"  #{ev['id']} {ev['kind']}: {p[:160]}")
print("\nERROR SIGNATURES:")
for r in store.conn.execute("SELECT * FROM error_signatures"):
    print(" ", dict(r))
store.close()
server.stop()