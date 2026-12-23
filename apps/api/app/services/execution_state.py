from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from app.models import WorkflowExecution


class ExecutionStatus(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"


LEGACY_COMPLETED_STATUS = "COMPLETED"
TERMINAL_STATUSES = {
    ExecutionStatus.SUCCEEDED.value,
    ExecutionStatus.FAILED.value,
    ExecutionStatus.CANCELLED.value,
    LEGACY_COMPLETED_STATUS,
}
VALID_TRANSITIONS = {
    ExecutionStatus.QUEUED.value: {
        ExecutionStatus.RUNNING.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.CANCELLED.value,
    },
    ExecutionStatus.RUNNING.value: {
        ExecutionStatus.WAITING_FOR_APPROVAL.value,
        ExecutionStatus.SUCCEEDED.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.CANCELLED.value,
        LEGACY_COMPLETED_STATUS,
    },
    ExecutionStatus.WAITING_FOR_APPROVAL.value: {
        ExecutionStatus.QUEUED.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.CANCELLED.value,
    },
}


class InvalidExecutionTransition(ValueError):
    def __init__(self, current: str, target: str):
        self.current = current
        self.target = target
        super().__init__("INVALID_STATE_TRANSITION")


def transition_execution(execution: WorkflowExecution, target: ExecutionStatus | str) -> None:
    target_value = target.value if isinstance(target, ExecutionStatus) else target
    current = execution.status
    if target_value not in VALID_TRANSITIONS.get(current, set()):
        raise InvalidExecutionTransition(current, target_value)
    now = datetime.now(timezone.utc)
    execution.status = target_value
    if target_value == ExecutionStatus.RUNNING.value:
        execution.started_at = execution.started_at or now
    if target_value in TERMINAL_STATUSES:
        execution.completed_at = now


def is_terminal_execution_status(status: str) -> bool:
    return status in TERMINAL_STATUSES
