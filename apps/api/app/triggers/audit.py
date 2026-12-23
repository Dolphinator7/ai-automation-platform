from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.orm import Session

from app.models import AuditEvent


def record_trigger_rejected(
    db: Session,
    *,
    tenant_id: str,
    workflow_id: str,
    correlation_id: str,
    trigger_type: str,
    reason_code: str,
) -> None:
    db.add(AuditEvent(
        id=str(uuid4()), tenant_id=tenant_id, actor_id=None,
        event_type="trigger_rejected", entity_type="workflow", entity_id=workflow_id,
        event_metadata={"workflow_id": workflow_id, "correlation_id": correlation_id, "trigger_type": trigger_type, "reason_code": reason_code},
        created_at=datetime.now(timezone.utc),
    ))
    db.commit()
