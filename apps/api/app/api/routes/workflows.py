from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.models import Workflow, WorkflowVersion
from app.schemas import WorkflowCreateRequest, WorkflowExecutionRequest, WorkflowVersionRequest
from app.services.workflow_execution import WorkflowExecutionService
from app.services.workflow_service import WorkflowService
from app.workflow_validation import WorkflowValidationError

router = APIRouter(prefix="/workflows", tags=["workflows"])


def workflow_payload(workflow: Workflow) -> dict[str, Any]:
    version = workflow.current_version_id
    return {
        "id": workflow.id,
        "tenant_id": workflow.tenant_id,
        "name": workflow.name,
        "description": workflow.description,
        "status": workflow.status,
        "current_version_id": version,
        "created_by": workflow.created_by,
        "created_at": workflow.created_at.isoformat() if workflow.created_at else None,
        "updated_at": workflow.updated_at.isoformat() if workflow.updated_at else None,
    }


@router.post("", status_code=201)
def create_workflow(
    payload: WorkflowCreateRequest,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).create_workflow(
            tenant_id=tenant_id,
            name=payload.name,
            description=payload.description,
            created_by="demo-user",
            definition=payload.definition.model_dump(),
        )
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=400, detail={"code": "WORKFLOW_INVALID", "message": str(exc)}) from exc
    return workflow_payload(workflow)


@router.get("")
def list_workflows(
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    workflows = WorkflowService(db).list_workflows_for_tenant(tenant_id)[:limit]
    return {"items": [workflow_payload(item) for item in workflows], "total": len(workflows)}


@router.get("/{workflow_id}")
def get_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).get_workflow(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Workflow does not belong to this tenant."})
    version = db.query(WorkflowVersion).filter_by(workflow_id=workflow.id).order_by(WorkflowVersion.version.desc()).first()
    return {
        **workflow_payload(workflow),
        "current_version": {
            "id": version.id,
            "version": version.version,
            "definition": version.definition,
            "created_at": version.created_at.isoformat(),
        } if version else None,
    }


@router.post("/{workflow_id}/versions")
def create_workflow_version(
    workflow_id: str,
    payload: WorkflowVersionRequest,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        version = WorkflowService(db).create_version(
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            created_by="demo-user",
            definition=payload.definition.model_dump(),
        )
    except PermissionError:
        raise HTTPException(status_code=403, detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Workflow does not belong to this tenant."})
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=400, detail={"code": "WORKFLOW_INVALID", "message": str(exc)}) from exc
    return {"id": version.id, "workflow_id": workflow_id, "version": version.version, "created_at": version.created_at.isoformat()}


@router.post("/{workflow_id}/activate")
def activate_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).activate_workflow(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Workflow does not belong to this tenant."})
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=400, detail={"code": "WORKFLOW_INVALID", "message": str(exc)}) from exc
    return workflow_payload(workflow)


@router.post("/{workflow_id}/deactivate")
def deactivate_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).deactivate_workflow(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Workflow does not belong to this tenant."})
    return workflow_payload(workflow)


@router.post("/{workflow_id}/execute")
def execute_workflow(
    workflow_id: str,
    payload: WorkflowExecutionRequest,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        execution = WorkflowExecutionService(db).enqueue_execution(
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            trigger_type=payload.trigger_type,
            idempotency_key=payload.idempotency_key,
            created_by="demo-user",
        )
    except PermissionError:
        raise HTTPException(status_code=403, detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Workflow does not belong to this tenant."})
    except ValueError as exc:
        code = str(exc)
        raise HTTPException(status_code=409 if code == "IDEMPOTENCY_CONFLICT" else 400, detail={"code": code, "message": str(exc)}) from exc
    return {
        "id": execution.id,
        "tenant_id": execution.tenant_id,
        "workflow_id": execution.workflow_id,
        "status": execution.status,
        "trigger_type": execution.trigger_type,
        "idempotency_key": execution.idempotency_key,
        "created_at": execution.created_at.isoformat(),
    }
