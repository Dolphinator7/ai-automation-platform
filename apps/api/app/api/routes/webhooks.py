from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.api.dependencies import get_webhook_tenant_id
from app.database import get_db
from app.observability.logging import safe_identifier
from app.models import AuditEvent, Workflow, WorkflowVersion
from app.rate_limiter import rate_limit_dependency
from app.schemas import WebhookExecutionResponse
from app.services.credential_service import CredentialService
from app.services.execution_submission import ExecutionSubmissionService
from app.triggers.audit import record_trigger_rejected
from app.triggers.base import TriggerRegistry
from app.triggers.webhook_signatures import create_webhook_signature_verifier

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

VALID_CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,255}$")
VALID_IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,255}$")
MAX_WEBHOOK_PAYLOAD_BYTES = 1_000_000


def normalize_correlation_id(value: str | None) -> str:
    if value is None:
        return str(uuid4())
    candidate = value.strip()
    if not candidate or VALID_CORRELATION_ID_PATTERN.fullmatch(candidate) is None or safe_identifier(candidate) != candidate:
        raise ValueError("CORRELATION_ID_INVALID")
    return candidate


async def read_json_payload(request: Request) -> tuple[Any, bytes]:
    content_type = request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json" and not content_type.endswith("+json"):
        raise HTTPException(415, detail={"code": "WEBHOOK_CONTENT_TYPE_UNSUPPORTED", "message": "Webhook content type must be JSON."})
    content_length = request.headers.get("Content-Length", "")
    if content_length.isdigit() and int(content_length) > MAX_WEBHOOK_PAYLOAD_BYTES:
        raise HTTPException(413, detail={"code": "WEBHOOK_PAYLOAD_TOO_LARGE", "message": "Webhook payload exceeds the allowed size."})
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_WEBHOOK_PAYLOAD_BYTES - len(body):
            raise HTTPException(413, detail={"code": "WEBHOOK_PAYLOAD_TOO_LARGE", "message": "Webhook payload exceeds the allowed size."})
        body.extend(chunk)
    raw_body = bytes(body)
    if not raw_body:
        raise HTTPException(400, detail={"code": "WEBHOOK_PAYLOAD_REQUIRED", "message": "Webhook payload is required."})
    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(400, detail={"code": "WEBHOOK_INVALID_JSON", "message": "Webhook payload must be valid JSON."}) from None
    if payload is None:
        raise HTTPException(400, detail={"code": "WEBHOOK_PAYLOAD_REQUIRED", "message": "Webhook payload is required."})
    return payload, raw_body


@router.post("/{workflow_id}", status_code=202)
async def trigger_workflow_webhook(
    workflow_id: str,
    request: Request,
    _rate_limit: None = Depends(rate_limit_dependency("webhook", ai_workflow=True)),
    db: Session = Depends(get_db),
    tenant_id: str = Depends(get_webhook_tenant_id),
) -> dict[str, Any]:
    try:
        correlation_id = normalize_correlation_id(request.headers.get("X-Correlation-ID") or getattr(getattr(request, "state", None), "correlation_id", None))
    except ValueError:
        raise HTTPException(400, detail={"code": "CORRELATION_ID_INVALID", "message": "X-Correlation-ID must be 1-255 safe characters."}) from None

    workflow = db.query(Workflow).filter_by(id=workflow_id, tenant_id=tenant_id).one_or_none()
    if workflow is None:
        # The same response for missing and foreign-tenant workflow IDs avoids confirming another tenant's resource.
        raise HTTPException(404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."})
    if workflow.status not in {"PUBLISHED", "ACTIVE"}:
        record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code="WORKFLOW_NOT_PUBLISHED")
        raise HTTPException(409, detail={"code": "WORKFLOW_NOT_PUBLISHED", "message": "Workflow is not published and cannot be executed."})

    version_id = workflow.published_version_id or workflow.current_version_id
    workflow_version = db.query(WorkflowVersion).filter_by(id=version_id, workflow_id=workflow.id).one_or_none()
    if workflow_version is None or (workflow.status == "PUBLISHED" and workflow_version.status != "PUBLISHED"):
        record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code="WORKFLOW_VERSION_UNAVAILABLE")
        raise HTTPException(409, detail={"code": "WORKFLOW_VERSION_UNAVAILABLE", "message": "Workflow does not have a published version available for execution."})

    trigger = (workflow_version.definition or {}).get("trigger", {})
    if trigger.get("type") != "webhook":
        record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code="TRIGGER_TYPE_MISMATCH")
        raise HTTPException(409, detail={"code": "TRIGGER_TYPE_MISMATCH", "message": "Workflow is not configured for webhook triggers."})

    try:
        payload, raw_body = await read_json_payload(request)
    except HTTPException as exc:
        record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code=str(exc.detail.get("code", "WEBHOOK_REQUEST_INVALID")))
        raise

    signature_config = trigger.get("signature")
    if isinstance(signature_config, dict):
        verifier = create_webhook_signature_verifier(CredentialService(db))
        if not verifier.verify(tenant_id=tenant_id, configuration=signature_config, raw_body=raw_body, headers=request.headers):
            record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code="WEBHOOK_SIGNATURE_INVALID")
            raise HTTPException(401, detail={"code": "WEBHOOK_SIGNATURE_INVALID", "message": "Webhook signature could not be verified."})

    raw_idempotency_key = request.headers.get("Idempotency-Key")
    if isinstance(signature_config, dict) and not raw_idempotency_key:
        record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code="IDEMPOTENCY_KEY_REQUIRED")
        raise HTTPException(400, detail={"code": "IDEMPOTENCY_KEY_REQUIRED", "message": "Signed webhooks require an idempotency key."})
    if raw_idempotency_key is not None and VALID_IDEMPOTENCY_KEY_PATTERN.fullmatch(raw_idempotency_key.strip()) is None:
        record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code="IDEMPOTENCY_KEY_INVALID")
        raise HTTPException(400, detail={"code": "IDEMPOTENCY_KEY_INVALID", "message": "Idempotency-Key must be 1-255 safe characters."})

    event = TriggerRegistry().normalize("webhook", payload, correlation_id)
    try:
        submitted = ExecutionSubmissionService(db).submit(
            tenant_id=tenant_id,
            workflow_id=workflow.id,
            workflow_version_id=workflow_version.id,
            trigger_type=event.trigger_type,
            idempotency_key=raw_idempotency_key.strip() if raw_idempotency_key else None,
            correlation_id=event.correlation_id,
            request_id=request.headers.get("X-Request-ID"),
            payload=event.payload,
            allow_idempotent_replay=True,
        )
    except ValueError as exc:
        safe_code = str(exc)
        record_trigger_rejected(db, tenant_id=tenant_id, workflow_id=workflow.id, correlation_id=correlation_id, trigger_type="webhook", reason_code=safe_code)
        raise HTTPException(409, detail={"code": safe_code, "message": "The workflow execution could not be queued safely."}) from None

    execution = submitted.execution
    return WebhookExecutionResponse(
        execution_id=execution.id,
        workflow_id=execution.workflow_id,
        workflow_version=submitted.workflow_version,
        status=execution.status,
        correlation_id=execution.correlation_id,
        created_at=execution.created_at.isoformat(),
        idempotency_key=execution.idempotency_key,
    ).model_dump()
