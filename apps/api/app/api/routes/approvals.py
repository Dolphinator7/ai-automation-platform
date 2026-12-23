from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_actor_id, get_tenant_id
from app.database import get_db
from app.models import Approval, User, Workflow, WorkflowExecution
from app.services.approval_service import ApprovalService

router = APIRouter(prefix="/approvals", tags=["approvals"])


class RejectRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


def payload(db: Session, item: Approval) -> dict[str, Any]:
    workflow = db.query(Workflow).filter_by(id=item.workflow_id, tenant_id=item.tenant_id).one_or_none()
    execution = db.query(WorkflowExecution).filter_by(id=item.execution_id, tenant_id=item.tenant_id).one_or_none()
    requester = db.query(User).filter_by(id=item.requested_by, tenant_id=item.tenant_id).one_or_none() if item.requested_by else None
    resolver = db.query(User).filter_by(id=item.resolved_by, tenant_id=item.tenant_id).one_or_none() if item.resolved_by else None
    return {"id": item.id, "tenant_id": item.tenant_id, "workflow_id": item.workflow_id,
            "workflow_name": workflow.name if workflow else "Workflow", "workflow_version_id": item.workflow_version_id,
            "execution_id": item.execution_id, "execution_status": execution.status if execution else None,
            "step_execution_id": item.step_execution_id, "step_id": item.step_id, "status": item.status,
            "action_type": item.action_type, "risk_level": item.risk_level,
            "action_summary": item.action_summary, "reason": item.reason,
            "requested_by": item.requested_by, "requested_by_name": requester.display_name if requester else None, "requested_at": item.requested_at.isoformat(),
            "expires_at": item.expires_at.isoformat(), "resolved_by": item.resolved_by,
            "resolved_at": item.resolved_at.isoformat() if item.resolved_at else None, "resolved_by_name": resolver.display_name if resolver else None,
            "resolution_reason": item.resolution_reason, "correlation_id": item.correlation_id}


def get_item(db: Session, tenant_id: str, approval_id: str) -> Approval:
    item = db.query(Approval).filter_by(id=approval_id).one_or_none()
    if item is None or item.tenant_id != tenant_id:
        raise HTTPException(404, detail={"code": "APPROVAL_NOT_FOUND", "message": "Approval was not found."})
    return item


def resolve(db: Session, tenant_id: str, approval_id: str, actor_id: str | None, outcome: str, reason: str | None):
    if not actor_id:
        raise HTTPException(401, detail={"code": "ACTOR_CONTEXT_MISSING", "message": "An approver identity is required."})
    try:
        return ApprovalService(db).resolve(approval_id=approval_id, tenant_id=tenant_id, actor_id=actor_id, outcome=outcome, reason=reason)
    except LookupError as exc:
        raise HTTPException(404, detail={"code": str(exc), "message": "Approval was not found."}) from exc
    except PermissionError as exc:
        message = (
            "The requester cannot approve or reject their own action."
            if str(exc) == "REQUESTER_CANNOT_APPROVE"
            else "You are not authorized to resolve this approval."
        )
        raise HTTPException(403, detail={"code": str(exc), "message": message}) from exc
    except ValueError as exc:
        status = 409 if str(exc) in {"APPROVAL_NOT_PENDING", "APPROVAL_EXPIRED", "APPROVAL_STALE"} else 422
        raise HTTPException(status, detail={"code": str(exc), "message": "Approval could not be resolved in its current state."}) from exc


@router.get("")
def list_approvals(db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id),
                   status: str | None = Query(default=None, pattern="^(PENDING|APPROVED|REJECTED|EXPIRED|CANCELLED)$"),
                   limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    query = db.query(Approval).filter_by(tenant_id=tenant_id)
    if status:
        query = query.filter_by(status=status)
    items = query.order_by(Approval.requested_at.desc()).limit(limit).all()
    return {"items": [payload(db, item) for item in items]}


@router.get("/{approval_id}")
def get_approval(approval_id: str, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id)) -> dict[str, Any]:
    return payload(db, get_item(db, tenant_id, approval_id))


@router.post("/{approval_id}/approve")
def approve(approval_id: str, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id),
           actor_id: str | None = Depends(get_actor_id)) -> dict[str, Any]:
    get_item(db, tenant_id, approval_id)
    return payload(db, resolve(db, tenant_id, approval_id, actor_id, "APPROVED", None))


@router.post("/{approval_id}/reject")
def reject(approval_id: str, body: RejectRequest, db: Session = Depends(get_db), tenant_id: str = Depends(get_tenant_id),
          actor_id: str | None = Depends(get_actor_id)) -> dict[str, Any]:
    get_item(db, tenant_id, approval_id)
    return payload(db, resolve(db, tenant_id, approval_id, actor_id, "REJECTED", body.reason))
