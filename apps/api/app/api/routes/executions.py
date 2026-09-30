from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.models import WorkflowExecution, WorkflowStepExecution
from app.schemas import WorkflowExecutionRetryRequest
from app.services.workflow_execution import WorkflowExecutionService

router = APIRouter(prefix="/executions", tags=["executions"])


def execution_payload(execution: WorkflowExecution) -> dict:
    return {
        "id": execution.id,
        "tenant_id": execution.tenant_id,
        "workflow_id": execution.workflow_id,
        "workflow_version_id": execution.workflow_version_id,
        "status": execution.status,
        "trigger_type": execution.trigger_type,
        "idempotency_key": execution.idempotency_key,
        "correlation_id": execution.correlation_id,
        "payload": execution.payload,
        "retry_count": execution.retry_count,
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
) -> dict:
    items = (
        db.query(WorkflowExecution)
        .filter_by(tenant_id=tenant_id)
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
        raise HTTPException(status_code=403, detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Execution does not belong to this tenant."})
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "EXECUTION_NOT_FOUND", "message": "Execution was not found."})

    step_executions = (
        db.query(WorkflowStepExecution)
        .filter_by(execution_id=execution.id)
        .order_by(WorkflowStepExecution.started_at.asc())
        .all()
    )
    return {
        **execution_payload(execution),
        "steps": [
            {
                "id": step.id,
                "step_id": step.step_id,
                "step_type": step.step_type,
                "status": step.status,
                "attempt": step.attempt,
                "started_at": step.started_at.isoformat() if step.started_at else None,
                "completed_at": step.completed_at.isoformat() if step.completed_at else None,
                "input": step.input,
                "output": step.output,
                "error_code": step.error_code,
                "error_message": step.error_message,
            }
            for step in step_executions
        ],
    }


@router.post("/{execution_id}/retry")
def retry_execution(
    execution_id: str,
    payload: WorkflowExecutionRetryRequest,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict:
    try:
        execution = WorkflowExecutionService(db).retry_execution(execution_id, tenant_id, reason=payload.reason)
    except PermissionError:
        raise HTTPException(status_code=403, detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Execution does not belong to this tenant."})
    except ValueError as exc:
        code = str(exc)
        raise HTTPException(status_code=409 if code in {"EXECUTION_NOT_RETRYABLE", "INVALID_STATE_TRANSITION"} else 404, detail={"code": code, "message": str(exc)}) from exc
    return execution_payload(execution)
