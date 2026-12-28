"""APE v2.1 — Autonomous Project Executor. Stdlib only (ADR-002)."""

from pathlib import Path

from ape.infra.envfile import load_env_file

# The .env file sits at the repo root, one level above the package. Loading
# it once at import gives every entry point (CLI, serve, scripts, tests) the
# same environment. A variable already set in the process wins; .env fills
# unset variables.
load_env_file(Path(__file__).resolve().parent.parent / ".env")

__version__ = "2.1.0"