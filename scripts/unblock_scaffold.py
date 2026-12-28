"""Unblock the scaffold task after the parser fix."""
import sys
sys.path.insert(0, r"E:\job\ape")
from ape.infra.store import Store

s = Store(r"E:\job\ape\data\ape.db")
t = s.get_task("T-d80c010dfb")
print("before:", t["status"])
s.transition(t["id"], "BLOCKED", "manual unblock: parser defect fixed")
s.transition(t["id"], "READY", "manual unblock: resume after parser fix")
s.execute("DELETE FROM counters WHERE name='calls:task:T-d80c010dfb'")
print("after:", s.get_task(t["id"])["status"])
s.close()