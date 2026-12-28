"""Task state machine (mission §6). Every transition is legal-checked + logged."""

from __future__ import annotations

from enum import Enum


class TaskState(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    TESTING = "TESTING"
    REVIEWING = "REVIEWING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    RECOVERING = "RECOVERING"
    CANCELLED = "CANCELLED"


#: Legal transitions. COMPLETED is only reachable from VERIFYING (ADR-008):
#: the completion pipeline is mandatory, so a claim without evidence cannot
#: complete a task. FAILED must pass through RECOVERING (justified retry) or
#: BLOCKED — a failed task never silently becomes completed.
LEGAL_TRANSITIONS: dict[str, set[str]] = {
    TaskState.PENDING: {TaskState.READY, TaskState.CANCELLED},
    TaskState.READY: {TaskState.RUNNING, TaskState.BLOCKED, TaskState.CANCELLED},
    TaskState.RUNNING: {TaskState.TESTING, TaskState.REVIEWING, TaskState.VERIFYING,
                        TaskState.RECOVERING, TaskState.FAILED, TaskState.BLOCKED,
                        TaskState.CANCELLED},
    TaskState.TESTING: {TaskState.REVIEWING, TaskState.RUNNING, TaskState.FAILED,
                        TaskState.BLOCKED, TaskState.RECOVERING, TaskState.CANCELLED},
    TaskState.REVIEWING: {TaskState.VERIFYING, TaskState.RUNNING, TaskState.FAILED,
                          TaskState.BLOCKED, TaskState.RECOVERING, TaskState.CANCELLED},
    TaskState.VERIFYING: {TaskState.COMPLETED, TaskState.RUNNING, TaskState.FAILED,
                          TaskState.BLOCKED, TaskState.RECOVERING, TaskState.CANCELLED},
    TaskState.FAILED: {TaskState.RECOVERING, TaskState.BLOCKED, TaskState.CANCELLED},
    TaskState.RECOVERING: {TaskState.RUNNING, TaskState.BLOCKED, TaskState.CANCELLED},
    TaskState.BLOCKED: {TaskState.READY, TaskState.CANCELLED},
    TaskState.COMPLETED: set(),
    TaskState.CANCELLED: set(),
}

TERMINAL = {TaskState.COMPLETED, TaskState.CANCELLED}


def task_state(value: str) -> TaskState:
    return TaskState(value)


def is_legal(frm: str, to: str) -> bool:
    if frm == to:
        return True
    return to in LEGAL_TRANSITIONS.get(frm, set())


def legal_targets(frm: str) -> set[str]:
    return set(LEGAL_TRANSITIONS.get(frm, set()))