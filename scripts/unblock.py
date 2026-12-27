"""Unblock a failed task and reset its call counter (pilot recovery helper).

Usage: python scripts/unblock.py <task-id>
"""
import sys
sys.path.insert(0, r"E:\job\ape")
from ape.store import Store

tid = sys.argv[1]
s = Store(r"E:\job\ape\data\ape.db")
t = s.get_task(tid)
print("before:", t["status"], t["title"])
s.transition(tid, "BLOCKED", "manual unblock: budget raised, parser fixed")
s.transition(tid, "READY", "manual unblock: resume")
s.execute("DELETE FROM counters WHERE name=?", (f"calls:task:{tid}",))
print("after:", s.get_task(tid)["status"])
s.close()