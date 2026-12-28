"""Execution runner: one execution thread at a time (rfc-v2.1 §10).

Extracted from the delivery server. The runner builds its own
Store/Orchestrator connections (the API keeps a separate read connection),
so a running project survives browser and terminal closure and the service
can be restarted onto persisted state.
"""

from __future__ import annotations

import threading

from ape.app.orchestrator import Orchestrator


class RunnerBusy(Exception):
    def __init__(self, pid: str):
        super().__init__(f"execution already active for {pid}")
        self.pid = pid


class ExecutionRunner:
    """One execution thread at a time (rfc-v2.1 §10)."""

    def __init__(self, server):
        self.server = server
        self._lock = threading.Lock()
        self._pid: str | None = None
        self._thread: threading.Thread | None = None
        self._result: dict | None = None
        self._orch: Orchestrator | None = None

    @property
    def active_pid(self) -> str | None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self._pid
            return None

    def start(self, pid: str) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                if self._pid == pid:
                    return  # already running this project
                raise RunnerBusy(self._pid or "")
        orch = self.server.build_orchestrator()
        thread = threading.Thread(target=self._run, args=(orch, pid),
                                   daemon=True)
        with self._lock:
            self._pid = pid
            self._thread = thread
            self._result = None
            self._orch = orch
        thread.start()

    def _run(self, orch: Orchestrator, pid: str) -> None:
        try:
            result = orch.run(pid)
        except Exception as exc:  # recorded in events by the orchestrator
            result = {"error": f"{type(exc).__name__}: {exc}"}
        with self._lock:
            self._result = result
        orch.store.add_event(pid, None, "run_finished", {
            "result": {k: v for k, v in result.items() if k != "recovery"}
            if isinstance(result, dict) else str(result)})

    def wait(self, timeout_s: float = 30.0) -> bool:
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        thread.join(timeout=timeout_s)
        return not thread.is_alive()

    def shutdown(self, timeout_s: float = 5.0) -> None:
        with self._lock:
            thread = self._thread
        if thread and thread.is_alive():
            self.server.control.command(self._pid or "", "stop",
                                         source="service-shutdown")
            thread.join(timeout=timeout_s)

    def close(self) -> None:
        """Shutdown the execution thread and close its store connection."""
        with self._lock:
            thread = self._thread
            orch = self._orch
        if thread and thread.is_alive():
            pid = self._pid
            if pid:
                try:
                    self.server.control.command(pid, "stop",
                                                source="service-shutdown")
                except Exception:
                    pass
            thread.join(timeout=5.0)
        if orch is not None:
            try:
                orch.store.close()
            except Exception:
                pass