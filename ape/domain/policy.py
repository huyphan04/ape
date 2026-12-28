"""Effective policy: configurable limits, persisted per project (mission §4.5).

Limits live in the `policy` table (snapshot per project, set at intake or via
`ape policy set`). Counters live in `counters`. Defaults here are the initial
suggested values from the spec; they are policy, not constants of the code.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS: dict[str, object] = {
    # anti-recursion (§4)
    "agent_concurrency": 1,
    "max_retries_per_signature": 2,
    "no_progress_threshold": 2,
    "max_decomposition_depth": 3,
    "max_tasks_per_project": 100,
    "concurrent_inference_requests": 1,
    # budgets (§4.5)
    "max_model_calls_per_task": 12,
    "max_model_calls_per_project": 400,
    "max_task_duration_s": 3600,
    "max_command_duration_s": 900,
    "max_context_tokens": 524288,
    # inference
    "max_output_tokens": 4096,
    "temperature": 0.2,
    # lock
    "lock_stale_s": 300,
    "lock_heartbeat_s": 15,
    # security / scope
    "deploy_requires_approval": True,
}

DATA_DIR = Path(os.environ.get("APE_DATA_DIR", r"E:\job\ape\data"))
CONFIG_PATH = DATA_DIR / "config.json"


def load_config() -> dict:
    """Runtime config: strata endpoint + data dir overrides. Env wins over file."""
    cfg: dict = {}
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            cfg = {}
    cfg.setdefault("strata_url", os.environ.get("APE_STRATA_URL", "http://192.168.1.200:8080"))
    cfg.setdefault("strata_key_env", "APE_STRATA_KEY")
    cfg.setdefault("strata_key_file", r"E:\strata_llm\api.txt")
    cfg.setdefault("data_dir", str(DATA_DIR))
    cfg.setdefault("ape_server_url", os.environ.get("APE_SERVER_URL", "http://127.0.0.1:8420"))
    return cfg


def strata_api_key(cfg: dict) -> str:
    env_name = cfg.get("strata_key_env", "APE_STRATA_KEY")
    key = os.environ.get(env_name, "").strip()
    if key:
        return key
    key_file = Path(cfg.get("strata_key_file", ""))
    if key_file and key_file.exists():
        for line in key_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            for token in line.replace(",", " ").split():
                if token.startswith("sk-strata-"):
                    return token
    return ""


class Policy:
    """Read/write effective policy for one project (limits persisted in DB)."""

    def __init__(self, store):
        self.store = store

    def limits(self, project_id: str) -> dict:
        return {**DEFAULTS, **self.store.get_policy(project_id)}

    def limit(self, project_id: str, key: str):
        return self.limits(project_id).get(key, DEFAULTS.get(key))

    def set_limit(self, project_id: str, key: str, value) -> None:
        if key not in DEFAULTS:
            raise KeyError(f"unknown policy key: {key}")
        self.store.set_policy(project_id, key, json.dumps(value))

    def counter(self, project_id: str, name: str) -> int:
        return self.store.get_counter(project_id, name)

    def bump(self, project_id: str, name: str, by: int = 1) -> int:
        return self.store.bump_counter(project_id, name, by)