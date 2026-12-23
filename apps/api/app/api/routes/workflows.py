from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.api.dependencies import get_actor_id, get_tenant_id
from app.database import get_db
from app.models import Workflow, WorkflowExecution, WorkflowVersion
from app.rate_limiter import rate_limit_dependency
from app.schemas import WorkflowCreateRequest, WorkflowDraftUpdateRequest, WorkflowExecutionRequest, WorkflowVersionRequest
from app.schemas import ManualTriggerRequest
from app.services.execution_submission import ExecutionSubmissionService
from app.services.workflow_execution import WorkflowExecutionService
from app.services.workflow_service import WorkflowService
from app.triggers.manual import ManualTriggerService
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
        "published_version_id": workflow.published_version_id,
        "created_by": workflow.created_by,
        "created_at": workflow.created_at.isoformat() if workflow.created_at else None,
        "updated_at": workflow.updated_at.isoformat() if workflow.updated_at else None,
    }


def version_payload(version: WorkflowVersion) -> dict[str, Any]:
    return {
        "id": version.id,
        "workflow_id": version.workflow_id,
        "version": version.version,
        "name": version.name,
        "description": version.description,
        "status": version.status,
        "definition": version.definition,
        "created_at": version.created_at.isoformat() if version.created_at else None,
        "published_at": version.published_at.isoformat() if version.published_at else None,
        "archived_at": version.archived_at.isoformat() if version.archived_at else None,
    }


@router.post("", status_code=201)
def create_workflow(
    payload: WorkflowCreateRequest,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    actor_id: str | None = Depends(get_actor_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).create_workflow(
            tenant_id=tenant_id,
            name=payload.name,
            description=payload.description,
            created_by=actor_id or "demo-user",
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
    current_version_ids = [item.current_version_id for item in workflows if item.current_version_id]
    versions = db.query(WorkflowVersion).filter(WorkflowVersion.id.in_(current_version_ids)).all() if current_version_ids else []
    version_by_id = {version.id: version for version in versions}
    last_execution_by_workflow: dict[str, WorkflowExecution] = {}
    if workflows:
        latest_executions = (
            db.query(WorkflowExecution)
            .filter(WorkflowExecution.tenant_id == tenant_id, WorkflowExecution.workflow_id.in_([item.id for item in workflows]))
            .order_by(WorkflowExecution.created_at.desc())
            .all()
        )
        for execution in latest_executions:
            last_execution_by_workflow.setdefault(execution.workflow_id, execution)
    return {
        "items": [
            {
                **workflow_payload(item),
                "current_version_number": version_by_id[item.current_version_id].version if item.current_version_id in version_by_id else None,
                "trigger_type": (version_by_id[item.current_version_id].definition.get("trigger") or {}).get("type") if item.current_version_id in version_by_id else None,
                "owner": item.creator.display_name if item.creator else item.created_by,
                "last_execution_at": last_execution_by_workflow[item.id].created_at.isoformat() if item.id in last_execution_by_workflow else None,
            }
            for item in workflows
        ],
        "total": len(workflows),
    }


@router.get("/{workflow_id}")
def get_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).get_workflow(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    version = db.query(WorkflowVersion).filter_by(id=workflow.current_version_id, workflow_id=workflow.id).one_or_none()
    published_version = db.query(WorkflowVersion).filter_by(id=workflow.published_version_id, workflow_id=workflow.id).one_or_none()
    return {
        **workflow_payload(workflow),
        "current_version": version_payload(version) if version else None,
        "published_version": version_payload(published_version) if published_version else None,
    }


@router.post("/{workflow_id}/duplicate", status_code=201)
def duplicate_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    actor_id: str | None = Depends(get_actor_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).duplicate_workflow(tenant_id, workflow_id, created_by=actor_id or "demo-user")
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    except WorkflowValidationError as exc:
        raise HTTPException(status_code=409, detail={"code": "WORKFLOW_DUPLICATION_UNAVAILABLE", "message": str(exc)}) from exc
    return workflow_payload(workflow)


@router.post("/{workflow_id}/drafts", status_code=201)
def create_workflow_draft(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    actor_id: str | None = Depends(get_actor_id),
) -> dict[str, Any]:
    try:
        version = WorkflowService(db).create_draft_from_published(tenant_id, workflow_id, created_by=actor_id or "demo-user")
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    except WorkflowValidationError as exc:
        archived = str(exc) == "Archived workflows cannot be edited."
        raise HTTPException(
            status_code=409 if archived else 400,
            detail={"code": "WORKFLOW_DRAFT_UNAVAILABLE" if archived else "WORKFLOW_INVALID", "message": str(exc)},
        ) from exc
    return version_payload(version)


@router.put("/{workflow_id}/draft")
def update_workflow_draft(
    workflow_id: str,
    payload: WorkflowDraftUpdateRequest,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    actor_id: str | None = Depends(get_actor_id),
) -> dict[str, Any]:
    try:
        version = WorkflowService(db).update_draft(
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            name=payload.name,
            description=payload.description,
            definition=payload.definition.model_dump(),
            updated_by=actor_id or "demo-user",
        )
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    except WorkflowValidationError as exc:
        archived = str(exc) == "Archived workflows cannot be edited."
        raise HTTPException(
            status_code=409 if archived else 400,
            detail={"code": "WORKFLOW_DRAFT_UNAVAILABLE" if archived else "WORKFLOW_INVALID", "message": str(exc)},
        ) from exc
    return version_payload(version)


@router.post("/{workflow_id}/validate")
def validate_workflow_draft(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        result = WorkflowService(db).validate_current_version(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    return result


@router.post("/{workflow_id}/publish")
def publish_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).publish_workflow(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    except WorkflowValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "WORKFLOW_VALIDATION_FAILED", "message": str(exc), "details": {"errors": exc.errors}},
        ) from exc
    return workflow_payload(workflow)


@router.post("/{workflow_id}/archive")
def archive_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        workflow = WorkflowService(db).archive_workflow(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    return workflow_payload(workflow)


@router.get("/{workflow_id}/versions")
def list_workflow_versions(
    workflow_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        versions = WorkflowService(db).list_versions(tenant_id, workflow_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    return {"items": [version_payload(version) for version in versions], "total": len(versions)}


@router.get("/{workflow_id}/versions/{version_id}")
def get_workflow_version(
    workflow_id: str,
    version_id: str,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        version = WorkflowService(db).get_version(tenant_id, workflow_id, version_id)
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_VERSION_NOT_FOUND", "message": "Workflow version was not found."}) from None
    return version_payload(version)


@router.post("/{workflow_id}/versions")
def create_workflow_version(
    workflow_id: str,
    payload: WorkflowVersionRequest,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
    actor_id: str | None = Depends(get_actor_id),
) -> dict[str, Any]:
    try:
        version = WorkflowService(db).create_version(
            workflow_id=workflow_id,
            tenant_id=tenant_id,
            created_by=actor_id or "demo-user",
            definition=payload.definition.model_dump(),
            name=payload.name,
            description=payload.description,
        )
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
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
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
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
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    return workflow_payload(workflow)


@router.post("/{workflow_id}/execute", status_code=202)
def execute_workflow(
    workflow_id: str,
    payload: WorkflowExecutionRequest,
    request: Request,
    _rate_limit: None = Depends(rate_limit_dependency("workflow", authenticated=True)),
    _ai_rate_limit: None = Depends(rate_limit_dependency("ai_workflow", authenticated=True, ai_workflow=True)),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        submitted = ExecutionSubmissionService(db).submit(
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            trigger_type=payload.trigger_type,
            idempotency_key=payload.idempotency_key,
            request_id=request.headers.get("X-Request-ID"),
            payload=payload.payload,
        )
        execution = submitted.execution
    except PermissionError:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    except ValueError as exc:
        code = str(exc)
        raise HTTPException(status_code=409 if code == "IDEMPOTENCY_CONFLICT" else 400, detail={"code": code, "message": str(exc)}) from exc
    return {
        "id": execution.id,
        "execution_id": execution.id,
        "tenant_id": execution.tenant_id,
        "workflow_id": execution.workflow_id,
        "status": execution.status,
        "workflow_version": submitted.workflow_version,
        "trigger_type": execution.trigger_type,
        "idempotency_key": execution.idempotency_key,
        "created_at": execution.created_at.isoformat(),
    }


@router.post("/{workflow_id}/trigger", status_code=202)
def trigger_workflow_manually(
    workflow_id: str,
    payload: ManualTriggerRequest,
    request: Request,
    _rate_limit: None = Depends(rate_limit_dependency("workflow", authenticated=True)),
    _ai_rate_limit: None = Depends(rate_limit_dependency("ai_workflow", authenticated=True, ai_workflow=True)),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    correlation_id = request.state.correlation_id
    if len(correlation_id) > 255 or re.fullmatch(r"[A-Za-z0-9._:-]+", correlation_id) is None:
        raise HTTPException(400, detail={"code": "CORRELATION_ID_INVALID", "message": "Correlation ID is invalid."})
    idempotency_key = request.headers.get("Idempotency-Key") or payload.idempotency_key
    try:
        submitted = ManualTriggerService(db).submit(
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            payload=payload.payload,
            correlation_id=correlation_id,
            request_id=request.headers.get("X-Request-ID"),
            idempotency_key=idempotency_key,
        )
    except PermissionError:
        raise HTTPException(404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."}) from None
    except ValueError as exc:
        code = str(exc)
        status = 409 if code in {"WORKFLOW_NOT_PUBLISHED", "TRIGGER_TYPE_MISMATCH", "IDEMPOTENCY_CONFLICT"} else 400
        raise HTTPException(status, detail={"code": code, "message": "The workflow could not be triggered safely."}) from None
    execution = submitted.execution
    return {
        "execution_id": execution.id,
        "workflow_id": workflow_id,
        "workflow_version": submitted.workflow_version,
        "status": execution.status,
        "trigger_type": execution.trigger_type,
        "correlation_id": execution.correlation_id,
        "created_at": execution.created_at.isoformat(),
    }
