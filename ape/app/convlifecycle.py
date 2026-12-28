"""Conversation Lifecycle Manager (mission §3.8, ADR-007).

Handoff records live in SQLite. Recovery reconstructs working context from
persisted artifacts only — conversation history is never the source of truth.
"""

from __future__ import annotations

from ape.domain.ports import ProjectStore


class ConversationLifecycle:
    def __init__(self, store: ProjectStore):
        self.store = store

    def start(self, project_id: str, external_id: str | None = None,
              kind: str = "dsh") -> str:
        return self.store.upsert_conversation(project_id, external_id, kind)

    def handoff(self, project_id: str, conversation_id: str | None = None) -> str:
        """Persist the current working state as a resume payload."""
        project = self.store.resolve_project(project_id)
        pid = project["id"]
        active = None
        for task in self.store.list_tasks(pid):
            if task["status"] in ("RUNNING", "TESTING", "REVIEWING", "VERIFYING",
                                  "RECOVERING"):
                active = task
                break
        checkpoint = self.store.last_checkpoint(pid)
        payload = {
            "project_id": pid,
            "project_status": project["status"],
            "active_task": active["id"] if active else None,
            "active_role": active["role"] if active else None,
            "last_checkpoint": checkpoint["git_commit"] if checkpoint else None,
            "usage": self.store.inference_usage(pid),
        }
        cid = conversation_id or self.start(pid)
        self.store.touch_conversation(cid, payload)
        return cid

    def recover(self, project_id: str) -> dict:
        """Rebuild resume context purely from persisted state."""
        project = self.store.resolve_project(project_id)
        pid = project["id"]
        conv = self.store.latest_conversation(pid)
        tasks = self.store.list_tasks(pid)
        active = [t for t in tasks if t["status"] in
                  ("RUNNING", "TESTING", "REVIEWING", "VERIFYING", "RECOVERING")]
        interrupted = [t for t in tasks if t["status"] in ("TESTING", "REVIEWING",
                                                           "VERIFYING")]
        return {
            "project": project,
            "conversation": conv,
            "active_tasks": active,
            "interrupted_in_pipeline": interrupted,
            "last_checkpoint": self.store.last_checkpoint(pid),
            "usage": self.store.inference_usage(pid),
            "task_counts": {
                s: sum(1 for t in tasks if t["status"] == s)
                for s in sorted({t["status"] for t in tasks})
            },
        }