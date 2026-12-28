"""v2.1 smoke: compile all + run the two v2.1 test modules directly.

Writes data/smoke-v21.txt with results. No pytest; stdlib unittest.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from ape.delivery.server import ApeServer  # noqa: E402

out = []
out.append(f"compile: ape/server.py {ApeServer.__module__}")

loader = unittest.TestLoader()
suite = unittest.TestSuite()
for name in ("test_control", "test_server"):
    mod = __import__(name)
    suite.addTests(loader.loadTestsFromModule(mod))

stream = __import__("io").StringIO()
result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
out.append(stream.getvalue())
out.append(f"ran={result.testsRun} failures={len(result.failures)} "
           f"errors={len(result.errors)}")
(REPO / "data" / "smoke-v21.txt").write_text("\n".join(out), encoding="utf-8")
print(out[-1])