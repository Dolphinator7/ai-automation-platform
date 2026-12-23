from __future__ import annotations

from datetime import datetime, timezone
import re
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_tenant_id
from app.database import get_db
from app.models import ErrorEvent, ExecutionJob, WorkflowExecution
from app.rate_limiter import rate_limit_health_status
from app.services.observability import OperationalMetrics
from app.services.error_events import normalise_error_code

router = APIRouter(prefix="/observability", tags=["observability"])
SAFE_ERROR_METADATA_KEYS = {"service", "provider", "action_type", "attempt", "duration_ms", "retry_count"}
SAFE_ERROR_TEXT = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def safe_error_metadata(value: dict | None) -> dict:
    safe = {}
    for key, item in (value or {}).items():
        if key in SAFE_ERROR_METADATA_KEYS and isinstance(item, (str, int, float, bool)):
            if isinstance(item, str):
                if SAFE_ERROR_TEXT.fullmatch(item) and "authorization" not in item.lower() and not item.lower().startswith(("bearer", "sk-")):
                    safe[key] = item
            else:
                safe[key] = item
    return safe


@router.get("/summary")
def summary(tenant_id: str = Depends(get_tenant_id), db: Session = Depends(get_db)) -> dict:
    return OperationalMetrics(db).summary(tenant_id)


@router.get("/executions")
def executions(tenant_id: str = Depends(get_tenant_id), db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=10000), status: str | None = Query(None, max_length=32)) -> dict:
    q = db.query(WorkflowExecution).filter_by(tenant_id=tenant_id)
    if status: q = q.filter_by(status=status.upper())
    total = q.count()
    rows = q.order_by(WorkflowExecution.created_at.desc()).offset(offset).limit(limit).all()
    return {"items": [{"id": r.id, "workflow_id": r.workflow_id, "status": r.status, "correlation_id": r.correlation_id, "retry_count": r.retry_count, "created_at": r.created_at.isoformat(), "started_at": r.started_at.isoformat() if r.started_at else None, "completed_at": r.completed_at.isoformat() if r.completed_at else None, "error_code": r.error_code} for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/errors")
def errors(tenant_id: str = Depends(get_tenant_id), db: Session = Depends(get_db), limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=10000), category: str | None = Query(None, max_length=32)) -> dict:
    q = db.query(ErrorEvent).filter(ErrorEvent.tenant_id == tenant_id)
    if category: q = q.filter_by(category=category.upper())
    total = q.count()
    rows = q.order_by(ErrorEvent.occurred_at.desc()).offset(offset).limit(limit).all()
    return {"items": [{"id": e.id, "execution_id": e.execution_id, "workflow_id": e.workflow_id, "step_id": e.step_id, "correlation_id": e.correlation_id, "error_code": e.error_code, "category": e.category, "severity": e.severity, "message": normalise_error_code(e.error_code)[1], "retryable": bool(e.retryable), "metadata": safe_error_metadata(e.event_metadata), "occurred_at": e.occurred_at.isoformat()} for e in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/workers")
def workers(tenant_id: str = Depends(get_tenant_id), db: Session = Depends(get_db)) -> dict:
    return OperationalMetrics(db).worker_snapshot()


@router.get("/queue")
def queue(tenant_id: str = Depends(get_tenant_id), db: Session = Depends(get_db)) -> dict:
    return OperationalMetrics(db).queue_snapshot(tenant_id)


@router.get("/health")
def health(tenant_id: str = Depends(get_tenant_id), db: Session = Depends(get_db)) -> dict:
    from app.config import settings
    components = {"api": "healthy", "database": "healthy", "queue": "healthy"}
    try:
        db.query(ExecutionJob.id).limit(1).all()
        snapshot = OperationalMetrics(db).worker_snapshot()
        components["worker"] = "healthy" if snapshot["healthy"] else ("stale" if snapshot["stale"] else "unknown")
        components["configuration"] = "healthy" if settings.database_url and settings.app_name else "unhealthy"
        components["optional_dependencies"] = "not_configured" if not settings.ai_api_key else "configured"
    except Exception:
        components["database"] = "unhealthy"
        components["queue"] = "unhealthy"
        components["worker"] = "unknown"
    components["rate_limit_backend"] = rate_limit_health_status()
    rate_limit_healthy = (
        components["rate_limit_backend"] == "healthy"
        if settings.auth_mode == "production"
        else True
    )
    state = "healthy" if components["database"] == "healthy" and components["queue"] == "healthy" and components["worker"] == "healthy" and rate_limit_healthy else "degraded"
    return {"status": state, "components": components, "checked_at": datetime.now(timezone.utc).isoformat()}
