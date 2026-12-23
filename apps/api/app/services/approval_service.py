from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy.orm import Session

from app.identity import ROLE_PERMISSIONS
from app.models import Approval, AuditEvent, ExecutionJob, Membership, User, WorkflowExecution, WorkflowStepExecution, WorkflowVersion
from app.services.execution_events import record_execution_event
from app.services.execution_state import ExecutionStatus, transition_execution


class ApprovalService:
    """Transactional approval lifecycle for the existing durable execution queue."""

    def __init__(self, db: Session):
        self.db = db

    def request(self, *, execution: WorkflowExecution, step: WorkflowStepExecution,
                action_type: str, risk_level: str, summary: dict, reason: str,
                requested_by: str | None = None, expires_minutes: int = 1440,
                job_id: str | None = None, worker_id: str | None = None) -> Approval:
        existing = self.db.query(Approval).filter_by(step_execution_id=step.id).with_for_update().one_or_none()
        if existing:
            return existing
        now = datetime.now(timezone.utc)
        approval = Approval(
            id=str(uuid4()), tenant_id=execution.tenant_id, workflow_id=execution.workflow_id,
            workflow_version_id=execution.workflow_version_id, execution_id=execution.id,
            step_execution_id=step.id, step_id=step.step_id, status="PENDING",
            action_type=action_type[:64], risk_level=risk_level, action_summary=summary,
            reason=reason[:1000], requested_by=requested_by, requested_at=now,
            expires_at=now + timedelta(minutes=expires_minutes), correlation_id=execution.correlation_id,
        )
        self.db.add(approval)
        step.status = "WAITING_FOR_APPROVAL"
        step.action_metadata = {**(step.action_metadata or {}), "approval_id": approval.id}
        transition_execution(execution, ExecutionStatus.WAITING_FOR_APPROVAL)
        execution.error_code = None
        execution.error_message = None
        job = self.db.query(ExecutionJob).filter_by(execution_id=execution.id, tenant_id=execution.tenant_id).with_for_update().one_or_none()
        if job is not None and job.status == "RUNNING":
            job.status = "WAITING_FOR_APPROVAL"
            job.locked_at = None
            job.locked_by = None
            job.updated_at = now
        elif job is not None and job.status != "WAITING_FOR_APPROVAL":
            raise ValueError("JOB_NOT_PAUSABLE")
        self.db.flush()
        self._audit(approval, "approval_requested", None)
        record_execution_event(self.db, execution, "approval_requested", job_id=job_id,
                               metadata={"approval_id": approval.id, "step_id": step.step_id,
                                         "action_type": action_type[:64], "risk_level": risk_level,
                                         "status": "PENDING"})
        self.db.commit()
        self.db.refresh(approval)
        return approval

    def resolve(self, *, approval_id: str, tenant_id: str, actor_id: str,
                outcome: str, reason: str | None = None) -> Approval:
        approval = self.db.query(Approval).filter_by(id=approval_id).with_for_update().one_or_none()
        if approval is None:
            raise LookupError("APPROVAL_NOT_FOUND")
        if approval.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        actor = self.db.query(User).filter_by(id=actor_id, status="ACTIVE").one_or_none()
        membership = self.db.query(Membership).filter_by(
            user_id=actor_id,
            tenant_id=tenant_id,
            status="ACTIVE",
        ).one_or_none()
        if actor is None or membership is None or "approvals.decide" not in ROLE_PERMISSIONS.get(membership.role, frozenset()):
            raise PermissionError("APPROVER_REQUIRED")
        if outcome not in {"APPROVED", "REJECTED"}:
            raise ValueError("APPROVAL_OUTCOME_INVALID")
        if approval.status != "PENDING":
            raise ValueError("APPROVAL_NOT_PENDING")
        now = datetime.now(timezone.utc)
        expires = approval.expires_at.replace(tzinfo=timezone.utc) if approval.expires_at.tzinfo is None else approval.expires_at
        if expires <= now:
            self._finish(approval, "EXPIRED", actor_id=None, reason="Approval expired.", now=now)
            self.db.commit()
            raise ValueError("APPROVAL_EXPIRED")
        execution = self.db.query(WorkflowExecution).filter_by(id=approval.execution_id, tenant_id=tenant_id).with_for_update().one_or_none()
        step = self.db.query(WorkflowStepExecution).filter_by(id=approval.step_execution_id, execution_id=approval.execution_id).with_for_update().one_or_none()
        version = self.db.query(WorkflowVersion).filter_by(id=approval.workflow_version_id, workflow_id=approval.workflow_id).one_or_none()
        if execution is None or step is None or version is None or execution.workflow_version_id != approval.workflow_version_id:
            raise ValueError("APPROVAL_STALE")
        if execution.status != ExecutionStatus.WAITING_FOR_APPROVAL.value or step.status != "WAITING_FOR_APPROVAL":
            raise ValueError("APPROVAL_STALE")
        job = self.db.query(ExecutionJob).filter_by(execution_id=execution.id, tenant_id=tenant_id).with_for_update().one_or_none()
        if job is None or job.status != "WAITING_FOR_APPROVAL":
            raise ValueError("APPROVAL_STALE")
        if approval.requested_by is not None and approval.requested_by == actor_id:
            raise PermissionError("REQUESTER_CANNOT_APPROVE")
        if outcome == "REJECTED" and not (reason and reason.strip()):
            raise ValueError("REJECTION_REASON_REQUIRED")
        approval.status = outcome
        approval.resolved_by = actor_id
        approval.resolved_at = now
        approval.resolution_reason = (reason or "Approved.")[:1000]
        if outcome == "APPROVED":
            transition_execution(execution, ExecutionStatus.QUEUED)
            step.status = "QUEUED"
            step.completed_at = None
            job.status = "QUEUED"
            job.available_at = now
            job.completed_at = None
            job.last_error = None
        else:
            step.status = "FAILED"
            step.error_code = "APPROVAL_REJECTED"
            step.error_message = "The requested action was rejected."
            step.completed_at = now
            transition_execution(execution, ExecutionStatus.FAILED)
            execution.error_code = "APPROVAL_REJECTED"
            execution.error_message = "A required action approval was rejected."
            job.status = "FAILED"
            job.completed_at = now
            job.last_error = "APPROVAL_REJECTED"
        job.locked_at = None
        job.locked_by = None
        job.updated_at = now
        self._audit(approval, "approval_approved" if outcome == "APPROVED" else "approval_rejected", actor_id)
        record_execution_event(self.db, execution, "approval_approved" if outcome == "APPROVED" else "approval_rejected",
                               job_id=job.id, metadata={"approval_id": approval.id, "step_id": approval.step_id,
                                                        "action_type": approval.action_type, "risk_level": approval.risk_level,
                                                        "status": outcome})
        if outcome == "APPROVED":
            record_execution_event(self.db, execution, "execution_resumed", job_id=job.id,
                                   metadata={"approval_id": approval.id, "status": "QUEUED"})
        self.db.commit()
        self.db.refresh(approval)
        return approval

    def expire_due(self, *, limit: int = 100) -> int:
        now = datetime.now(timezone.utc)
        pending = self.db.query(Approval).filter_by(status="PENDING").order_by(Approval.expires_at.asc()).with_for_update(skip_locked=True).limit(limit).all()
        count = 0
        for item in pending:
            expiry = item.expires_at.replace(tzinfo=timezone.utc) if item.expires_at.tzinfo is None else item.expires_at
            if expiry > now:
                continue
            self._finish(item, "EXPIRED", actor_id=None, reason="Approval expired.", now=now)
            count += 1
        if count:
            self.db.commit()
        else:
            self.db.rollback()
        return count

    def _finish(self, approval: Approval, status: str, *, actor_id: str | None, reason: str, now: datetime) -> None:
        execution = self.db.query(WorkflowExecution).filter_by(id=approval.execution_id, tenant_id=approval.tenant_id).with_for_update().one_or_none()
        step = self.db.query(WorkflowStepExecution).filter_by(id=approval.step_execution_id).with_for_update().one_or_none()
        job = self.db.query(ExecutionJob).filter_by(execution_id=approval.execution_id, tenant_id=approval.tenant_id).with_for_update().one_or_none()
        approval.status = status
        approval.resolved_at = now
        approval.resolved_by = actor_id
        approval.resolution_reason = reason
        if execution and execution.status == ExecutionStatus.WAITING_FOR_APPROVAL.value:
            transition_execution(execution, ExecutionStatus.FAILED)
            execution.error_code = "APPROVAL_EXPIRED"
            execution.error_message = "A required action approval expired."
            record_execution_event(self.db, execution, "approval_expired", job_id=job.id if job else None,
                                   metadata={"approval_id": approval.id, "step_id": approval.step_id,
                                             "action_type": approval.action_type, "risk_level": approval.risk_level, "status": status})
        if step and step.status == "WAITING_FOR_APPROVAL":
            step.status = "FAILED"
            step.error_code = "APPROVAL_EXPIRED"
            step.error_message = "The required approval expired."
            step.completed_at = now
        if job and job.status == "WAITING_FOR_APPROVAL":
            job.status = "FAILED"
            job.completed_at = now
            job.last_error = "APPROVAL_EXPIRED"
            job.updated_at = now
        self._audit(approval, "approval_expired", actor_id)

    def _audit(self, approval: Approval, event: str, actor_id: str | None) -> None:
        now = datetime.now(timezone.utc)
        requested = approval.requested_at.replace(tzinfo=timezone.utc) if approval.requested_at.tzinfo is None else approval.requested_at
        latency_ms = max(0, int((now - requested).total_seconds() * 1000))
        self.db.add(AuditEvent(id=str(uuid4()), tenant_id=approval.tenant_id, actor_id=actor_id,
                               event_type=event, entity_type="approval", entity_id=approval.id,
                               event_metadata={"approval_id": approval.id, "workflow_id": approval.workflow_id,
                                               "workflow_version_id": approval.workflow_version_id,
                                               "execution_id": approval.execution_id, "step_id": approval.step_id,
                                               "action_type": approval.action_type, "risk_level": approval.risk_level,
                                               "status": approval.status, "correlation_id": approval.correlation_id,
                                               "approval_latency_ms": latency_ms}))
