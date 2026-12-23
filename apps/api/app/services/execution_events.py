from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.orm import Session

from app.models import ExecutionEvent, WorkflowExecution

logger = logging.getLogger("atlasops.execution")
SAFE_METADATA_FIELDS = {
    "request_id",
    "job_id",
    "worker_id",
    "step_id",
    "action_type",
    "status",
    "attempt",
    "retryable",
    "retry_count",
    "duration_ms",
    "http_status_code",
    "error_code",
    "parent_execution_id",
    "reason_code",
    "approval_id",
    "risk_level",
    "approval_latency_ms",
    "correlation_id",
}
SAFE_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,255}$")
MAX_EVENT_METADATA_BYTES = 4096


def safe_event_metadata(values: dict | None) -> dict:
    safe: dict[str, str | int | float | bool | None] = {}
    for key, value in (values or {}).items():
        if key not in SAFE_METADATA_FIELDS:
            continue
        if isinstance(value, str):
            safe[key] = value[:255] if SAFE_CODE_PATTERN.fullmatch(value) else "REDACTED"
        elif value is None or isinstance(value, (int, float, bool)):
            safe[key] = value
    encoded = json.dumps(safe, separators=(",", ":"), ensure_ascii=True)
    if len(encoded.encode()) > MAX_EVENT_METADATA_BYTES:
        return {"reason_code": "EVENT_METADATA_LIMIT"}
    return safe


def record_execution_event(
    db: Session,
    execution: WorkflowExecution,
    event_type: str,
    *,
    job_id: str | None = None,
    metadata: dict | None = None,
    commit: bool = False,
) -> ExecutionEvent:
    safe_metadata = safe_event_metadata(metadata)
    event = ExecutionEvent(
        id=str(uuid4()),
        tenant_id=execution.tenant_id,
        execution_id=execution.id,
        job_id=job_id,
        event_type=event_type,
        event_metadata=safe_metadata,
        created_at=datetime.now(timezone.utc),
    )
    db.add(event)
    log_fields = dict(safe_metadata)
    log_fields.update(
        {
            "request_id": safe_metadata.get("request_id") or _safe_string(execution.request_id),
            "execution_id": execution.id,
            "workflow_id": execution.workflow_id,
            "tenant_id": execution.tenant_id,
            "correlation_id": execution.correlation_id,
            "job_id": job_id,
        }
    )
    log_execution_event(event_type, **log_fields)
    if commit:
        db.commit()
        db.refresh(event)
    return event


def log_execution_event(event_type: str, **fields: object) -> None:
    allowed = {
        "request_id",
        "execution_id",
        "workflow_id",
        "tenant_id",
        "correlation_id",
        "job_id",
        "worker_id",
        "step_id",
        "action_type",
        "status",
        "attempt",
        "retryable",
        "retry_count",
        "duration_ms",
        "http_status_code",
        "error_code",
        "reason_code",
        "approval_id",
        "risk_level",
        "approval_latency_ms",
        "correlation_id",
    }
    safe_fields = {
        key: _safe_string(value) if isinstance(value, str) else value
        for key, value in fields.items()
        if key in allowed and (value is None or isinstance(value, (str, int, float, bool)))
    }
    safe_fields["event_type"] = event_type[:64]
    logger.info("execution_lifecycle", extra=safe_fields)


def _safe_string(value: str | None) -> str | None:
    if value is None:
        return None
    return value[:255] if SAFE_CODE_PATTERN.fullmatch(value) else "REDACTED"
