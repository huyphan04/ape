"""Control plane: persisted desired-state commands for one project (v2.1).

Both interfaces (Web Dashboard, CLI) issue control commands here. Last-write-wins
on `desired_state`, with a recorded generation so conflicts stay visible in the
event history. The Orchestrator samples this state between tasks and applies it
once; the runner resets it to `idle` after applying.

Desired states:
- run      — start or resume: spawn/re-arm the execution loop.
- paused   — stop scheduling new work, checkpoint the current operation.
- stopped  — safe cancellation between tasks; the in-flight task keeps its state.
- idle     — nothing pending (set after a command is applied).
"""

from __future__ import annotations

from ape.domain.ports import ProjectStore

COMMAND_TO_DESIRED = {"start": "run", "resume": "run",
                      "pause": "paused", "stop": "stopped"}
DESIRED_STATES = ("idle", "run", "paused", "stopped")


class ControlPlane:
    def __init__(self, store: ProjectStore):
        self.store = store

    # -------------------------------------------------------------- queries
    def state(self, pid: str) -> dict:
        return self.store.control_state(pid)

    def desired(self, pid: str) -> str:
        return self.state(pid)["desired_state"]

    # ------------------------------------------------------------ commands
    def command(self, pid: str, kind: str, source: str = "local",
                reason: str = "") -> dict:
        """Record one control command. Returns the resulting control state."""
        if kind not in COMMAND_TO_DESIRED:
            raise KeyError(f"unknown control command: {kind!r}")
        cur = self.state(pid)
        generation = cur["generation"] + 1
        desired = COMMAND_TO_DESIRED[kind]
        state = self.store.set_control(pid, desired, generation, reason)
        self.store.add_event(pid, None, "command", {
            "command": kind, "source": source, "reason": reason,
            "desired": desired, "generation": generation})
        return state

    def idle(self, pid: str, note: str = "") -> dict:
        """Consume the current desired state (called by the runner after apply)."""
        cur = self.state(pid)
        return self.store.set_control(pid, "idle", cur["generation"], note)