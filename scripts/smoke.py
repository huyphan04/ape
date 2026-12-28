"""Quick import + parse smoke (dev script, not part of the suite)."""
import sys
sys.path.insert(0, r"E:\job\ape")
from ape.infra import execeng, lockfile, store, strata
from ape.domain import dag, fsm, policy, roles
from ape.domain import antirecursion
from ape.app import agent, antislop, convlifecycle, intake, orchestrator, verify
from ape.delivery import cli
print("imports ok")
from ape.app.agent import parse_action
a = parse_action('blah blah\n```json\n{"action":"run","command":"go test ./..."}\n```')
print("parsed:", a.kind, a.payload)
a2 = parse_action('{"action":"spawn_agent","name":"x"}')
print("unknown kept:", a2.kind)
try:
    parse_action("no json here")
except Exception as e:
    print("parse error ok:", type(e).__name__)