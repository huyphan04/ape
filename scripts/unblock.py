"""Unblock a failed task and reset its call counter (pilot recovery helper).

Usage: python scripts/unblock.py <task-id>
"""
import sys
sys.path.insert(0, r"E:\job\ape")
from ape.infra.store import Store

tid = sys.argv[1]
s = Store(r"E:\job\ape\data\ape.db")
t = s.get_task(tid)
print("before:", t["status"], t["title"])
s.transition(tid, "BLOCKED", "manual unblock: budget raised, parser fixed")
s.transition(tid, "READY", "manual unblock: resume")
s.execute("DELETE FROM counters WHERE name=?", (f"calls:task:{tid}",))
# The project-level call counter is a separate failure class (project budget
# exhaustion fails any task immediately); reset it with the task counter so a
# future unblock never leaves a stale exhausted project counter behind.
s.execute("DELETE FROM counters WHERE project_id=? AND name='calls:project'",
          (t["project_id"],))
print("after:", s.get_task(tid)["status"])
s.close()