from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.models import Workflow, WorkflowExecution, WorkflowVersion
from app.schemas import WebhookExecutionResponse
from app.services.workflow_execution import WorkflowExecutionService

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


VALID_CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,255}$")
MAX_WEBHOOK_PAYLOAD_BYTES = 1_000_000


def normalize_correlation_id(value: str | None) -> str:
    if value is None:
        return str(uuid4())

    candidate = value.strip()
    if not candidate or len(candidate) > 255 or VALID_CORRELATION_ID_PATTERN.fullmatch(candidate) is None:
        raise ValueError("CORRELATION_ID_INVALID")
    return candidate


async def read_json_payload(request: Request) -> Any:
    raw_body = await request.body()
    if not raw_body:
        raise HTTPException(
            status_code=400,
            detail={"code": "WEBHOOK_PAYLOAD_REQUIRED", "message": "Webhook payload is required."},
        )
    if len(raw_body) > MAX_WEBHOOK_PAYLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"code": "WEBHOOK_PAYLOAD_TOO_LARGE", "message": "Webhook payload exceeds the allowed size."},
        )

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "WEBHOOK_INVALID_JSON", "message": "Webhook payload must be valid JSON."},
        ) from exc

    if payload is None:
        raise HTTPException(
            status_code=400,
            detail={"code": "WEBHOOK_PAYLOAD_REQUIRED", "message": "Webhook payload is required."},
        )
    return payload


@router.post("/{workflow_id}", status_code=200)
async def trigger_workflow_webhook(
    workflow_id: str,
    request: Request,
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_tenant_id),
) -> dict[str, Any]:
    try:
        correlation_id = normalize_correlation_id(request.headers.get("X-Correlation-ID"))
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "CORRELATION_ID_INVALID", "message": "X-Correlation-ID must be 1-255 characters of letters, numbers, dots, dashes, underscores, or colons."},
        ) from exc

    try:
        payload = await read_json_payload(request)
    except HTTPException:
        raise

    workflow = db.query(Workflow).filter_by(id=workflow_id).one_or_none()
    if workflow is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."},
        )
    if workflow.tenant_id != tenant_id:
        raise HTTPException(
            status_code=403,
            detail={"code": "TENANT_SCOPE_VIOLATION", "message": "Workflow does not belong to this tenant."},
        )
    if workflow.status != "ACTIVE":
        raise HTTPException(
            status_code=409,
            detail={"code": "WORKFLOW_NOT_PUBLISHED", "message": "Workflow is not active and cannot be executed."},
        )

    workflow_version = (
        db.query(WorkflowVersion)
        .filter_by(id=workflow.current_version_id)
        .one_or_none()
    )
    if workflow_version is None:
        raise HTTPException(
            status_code=409,
            detail={"code": "WORKFLOW_VERSION_UNAVAILABLE", "message": "Workflow does not have a published version available for execution."},
        )

    idempotency_key = request.headers.get("Idempotency-Key")
    if idempotency_key is not None and not idempotency_key.strip():
        raise HTTPException(
            status_code=400,
            detail={"code": "IDEMPOTENCY_KEY_INVALID", "message": "Idempotency-Key must be a non-empty string when provided."},
        )

    execution_service = WorkflowExecutionService(db)
    existing_execution = None
    if idempotency_key:
        existing_execution = execution_service.get_execution_by_idempotency_key(
            tenant_id=tenant_id,
            workflow_id=workflow.id,
            idempotency_key=idempotency_key.strip(),
        )
        if existing_execution is not None:
            return WebhookExecutionResponse(
                execution_id=existing_execution.id,
                workflow_id=existing_execution.workflow_id,
                workflow_version=workflow_version.version,
                status=existing_execution.status,
                correlation_id=existing_execution.correlation_id,
                idempotency_key=existing_execution.idempotency_key,
            ).model_dump()

    try:
        execution = execution_service.enqueue_execution(
            tenant_id=tenant_id,
            workflow_id=workflow.id,
            trigger_type="webhook",
            idempotency_key=idempotency_key.strip() if idempotency_key else None,
            correlation_id=correlation_id,
            payload=payload,
        )
        execution = execution_service.execute_execution(execution.id, tenant_id)
    except ValueError as exc:
        safe_code = str(exc)
        safe_message = "The workflow could not be completed safely."
        raise HTTPException(
            status_code=500,
            detail={
                "code": safe_code,
                "message": safe_message,
                "details": {
                    "workflow_id": workflow.id,
                    "workflow_version": workflow_version.version,
                    "correlation_id": correlation_id,
                },
            },
        ) from exc

    return WebhookExecutionResponse(
        execution_id=execution.id,
        workflow_id=execution.workflow_id,
        workflow_version=workflow_version.version,
        status=execution.status,
        correlation_id=execution.correlation_id,
        idempotency_key=execution.idempotency_key,
    ).model_dump()
