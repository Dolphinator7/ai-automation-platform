from __future__ import annotations

from uuid import uuid4
from sqlalchemy.orm import Session
from app.models import ErrorEvent, WorkflowExecution

_ERRORS = {
    "AI_PROVIDER": ("AI_PROVIDER", "AI provider invocation failed safely."),
    "AI_OUTPUT_INVALID": ("AI_VALIDATION", "AI output did not pass schema validation."),
    "INTEGRATION": ("INTEGRATION", "An integration operation failed safely."),
    "WORKER_DATABASE": ("DATABASE", "A database operation failed safely."),
    "WORKER_": ("QUEUE", "A worker could not complete the queued operation."),
}


def normalise_error_code(code: str | None) -> tuple[str, str]:
    safe = code if isinstance(code, str) and code.replace("_", "").isalnum() and len(code) <= 64 else "SYSTEM_ERROR"
    for prefix, result in _ERRORS.items():
        if safe.startswith(prefix):
            return result
    if safe == "AI_OUTPUT_INVALID":
        return "AI_VALIDATION", "AI output did not pass schema validation."
    if safe == "REQUEST_VALIDATION_FAILED":
        return "VALIDATION", "The operation failed validation."
    return "WORKFLOW", "Workflow execution failed safely."


def record_execution_error(db: Session, execution: WorkflowExecution, code: str | None, *, retryable: bool = False, step_id: str | None = None) -> ErrorEvent:
    category, message = normalise_error_code(code)
    event = ErrorEvent(id=str(uuid4()), tenant_id=execution.tenant_id, correlation_id=execution.correlation_id,
        execution_id=execution.id, workflow_id=execution.workflow_id, step_id=step_id,
        error_code=(code if code and code.isascii() and code.replace("_", "").isalnum() and len(code) <= 64 else "SYSTEM_ERROR"),
        category=category, severity="ERROR", message=message, retryable=retryable, event_metadata={})
    db.add(event)
    return event
