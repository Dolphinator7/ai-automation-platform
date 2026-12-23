from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.models import ExecutionEvent, WorkflowExecution, WorkflowStepExecution
from app.rate_limiter import rate_limit_dependency
from app.schemas import WorkflowExecutionRetryRequest
from app.services.execution_submission import ExecutionSubmissionService
from app.services.workflow_execution import WorkflowExecutionService

router = APIRouter(prefix="/executions", tags=["executions"])
SENSITIVE_FIELD_PATTERN = re.compile(r"(?:authorization|cookie|secret|password|access[_-]?token|refresh[_-]?token|api[_-]?key|access[_-]?key|credential[_-]?payload)", re.IGNORECASE)
BEARER_TOKEN_PATTERN = re.compile(r"\bBearer\s+[^\s,;\"']+", re.IGNORECASE)


def safe_execution_detail(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if isinstance(key, str) and SENSITIVE_FIELD_PATTERN.search(key) else safe_execution_detail(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [safe_execution_detail(item) for item in value]
    if isinstance(value, str):
        return BEARER_TOKEN_PATTERN.sub("Bearer [REDACTED]", value)
    return value


def execution_duration_ms(execution: WorkflowExecution) -> int | None:
    if execution.started_at is None:
        return None
    started_at = execution.started_at
    ended_at = execution.completed_at or datetime.now(timezone.utc)
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    if ended_at.tzinfo is None:
        ended_at = ended_at.replace(tzinfo=timezone.utc)
    return max(0, int((ended_at - started_at).total_seconds() * 1000))


def execution_queue_wait_ms(execution: WorkflowExecution) -> int | None:
    if execution.started_at is None:
        return None
    created = execution.created_at.replace(tzinfo=timezone.utc) if execution.created_at.tzinfo is None else execution.created_at
    started = execution.started_at.replace(tzinfo=timezone.utc) if execution.started_at.tzinfo is None else execution.started_at
    return max(0, int((started - created).total_seconds() * 1000))


def execution_payload(execution: WorkflowExecution) -> dict:
    return {
        "id": execution.id,
        "tenant_id": execution.tenant_id,
        "workflow_id": execution.workflow_id,
        "workflow_version_id": execution.workflow_version_id,
        "workflow_version": execution.workflow_version.version if execution.workflow_version else None,
        "status": execution.status,
        "trigger_type": execution.trigger_type,
        "idempotency_key": execution.idempotency_key,
        "correlation_id": execution.correlation_id,
        "payload": execution.payload,
        "retry_count": execution.retry_count,
        "duration_ms": execution_duration_ms(execution),
        "queue_wait_ms": execution_queue_wait_ms(execution),
        "cancel_requested": execution.cancel_requested_at is not None,
        "started_at": execution.started_at.isoformat() if execution.started_at else None,
        "completed_at": execution.completed_at.isoformat() if execution.completed_at else None,
        "created_at": execution.created_at.isoformat(),
        "error_code": execution.error_code,
        "error_message": execution.error_message,
    }


@router.get("")
def list_executions(
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    limit: int = Query(default=50, ge=1, le=200),
    workflow_id: str | None = Query(default=None),
) -> dict:
    query = db.query(WorkflowExecution).filter_by(tenant_id=tenant_id)
    if workflow_id is not None:
        query = query.filter_by(workflow_id=workflow_id)
    items = (
        query
        .order_by(WorkflowExecution.created_at.desc())
        .limit(limit)
        .all()
    )
    return {"items": [execution_payload(item) for item in items], "total": len(items)}


@router.get("/{execution_id}")
def get_execution(
    execution_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    try:
        execution = WorkflowExecutionService(db).get_execution_for_tenant(tenant_id, execution_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "EXECUTION_NOT_FOUND", "message": "Execution was not found."}) from None
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "EXECUTION_NOT_FOUND", "message": "Execution was not found."})

    step_executions = (
        db.query(WorkflowStepExecution)
        .filter_by(execution_id=execution.id)
        .order_by(WorkflowStepExecution.started_at.asc())
        .all()
    )
    from app.models import Approval
    approval_rows = db.query(Approval).filter_by(execution_id=execution.id, tenant_id=tenant_id).all()
    now = datetime.now(timezone.utc)
    approval_wait_ms = sum(max(0, int((((item.resolved_at or now).replace(tzinfo=timezone.utc) if (item.resolved_at or now).tzinfo is None else (item.resolved_at or now)) - (item.requested_at.replace(tzinfo=timezone.utc) if item.requested_at.tzinfo is None else item.requested_at)).total_seconds() * 1000)) for item in approval_rows)
    events = (
        db.query(ExecutionEvent)
        .filter_by(execution_id=execution.id, tenant_id=tenant_id)
        .order_by(ExecutionEvent.created_at.asc())
        .all()
    )
    return {
        **execution_payload(execution),
        "approval_wait_ms": approval_wait_ms,
        "steps": [
            {
                "id": step.id,
                "step_id": step.step_id,
                "step_type": step.step_type,
                "action_type": step.action_type,
                "status": step.status,
                "attempt": step.attempt,
                "duration_ms": step.duration_ms,
                "retry_count": step.retry_count,
                "http_status_code": step.http_status_code,
                "metadata": safe_execution_detail(step.action_metadata),
                "started_at": step.started_at.isoformat() if step.started_at else None,
                "completed_at": step.completed_at.isoformat() if step.completed_at else None,
                "input": safe_execution_detail(step.input),
                "output": safe_execution_detail(step.output),
                "error_code": step.error_code,
                "error_message": step.error_message,
            }
            for step in step_executions
        ],
        "events": [
            {
                "event_type": event.event_type,
                "metadata": {key: value for key, value in event.event_metadata.items() if key not in {"worker_id", "job_id", "request_id"}},
                "created_at": event.created_at.isoformat(),
            }
            for event in events
        ],
    }


@router.post("/{execution_id}/retry", status_code=202)
def retry_execution(
    execution_id: str,
    payload: WorkflowExecutionRetryRequest,
    request: Request,
    _rate_limit: None = Depends(rate_limit_dependency("workflow", authenticated=True)),
    _ai_rate_limit: None = Depends(rate_limit_dependency("ai_workflow", authenticated=True, ai_workflow=True)),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    try:
        submitted = ExecutionSubmissionService(db).submit_retry(
            tenant_id=tenant_id,
            execution_id=execution_id,
            request_id=request.headers.get("X-Request-ID"),
        )
        execution = submitted.execution
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "EXECUTION_NOT_FOUND", "message": "Execution was not found."}) from None
    except ValueError as exc:
        code = str(exc)
        raise HTTPException(status_code=409 if code in {"EXECUTION_NOT_RETRYABLE", "INVALID_STATE_TRANSITION"} else 404, detail={"code": code, "message": str(exc)}) from exc
    return {**execution_payload(execution), "workflow_version": submitted.workflow_version, "retry_of_execution_id": execution_id}


@router.post("/{execution_id}/cancel", status_code=202)
def cancel_execution(
    execution_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    try:
        execution = ExecutionSubmissionService(db).cancel(tenant_id=tenant_id, execution_id=execution_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "EXECUTION_NOT_FOUND", "message": "Execution was not found."}) from None
    except ValueError as exc:
        code = str(exc)
        raise HTTPException(
            status_code=404 if code == "EXECUTION_NOT_FOUND" else 409,
            detail={"code": code, "message": "Execution cannot be cancelled in its current state."},
        ) from exc
    return execution_payload(execution)
