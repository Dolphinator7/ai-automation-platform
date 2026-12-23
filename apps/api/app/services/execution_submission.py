from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.models import AuditEvent, ExecutionJob, WorkflowExecution, WorkflowVersion
from app.models import Approval, WorkflowStepExecution
from app.services.execution_events import record_execution_event
from app.services.execution_state import ExecutionStatus, InvalidExecutionTransition, transition_execution
from app.services.job_queue import DatabaseJobQueue, JobQueue
from app.services.workflow_execution import WorkflowExecutionService


@dataclass(frozen=True, slots=True)
class SubmittedExecution:
    execution: WorkflowExecution
    job: ExecutionJob | None
    workflow_version: int
    created: bool = True


class ExecutionSubmissionService:
    def __init__(self, db: Session, job_queue: JobQueue | None = None):
        self.db = db
        self.job_queue = job_queue or DatabaseJobQueue(db)

    def submit(
        self,
        *,
        tenant_id: str,
        workflow_id: str,
        trigger_type: str,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        request_id: str | None = None,
        payload: dict | list | None = None,
        workflow_version_id: str | None = None,
        parent_execution_id: str | None = None,
        allow_idempotent_replay: bool = False,
    ) -> SubmittedExecution:
        normalized_key = idempotency_key.strip() if isinstance(idempotency_key, str) else None
        if normalized_key:
            existing = WorkflowExecutionService(self.db).get_execution_by_idempotency_key(
                tenant_id=tenant_id,
                workflow_id=workflow_id,
                idempotency_key=normalized_key,
            )
            if existing is not None:
                if not allow_idempotent_replay:
                    raise ValueError("IDEMPOTENCY_CONFLICT")
                job = self.job_queue.get_for_execution(execution_id=existing.id, tenant_id=tenant_id)
                if job is None and existing.status == ExecutionStatus.QUEUED.value:
                    job = self.job_queue.enqueue(tenant_id=tenant_id, execution_id=existing.id)
                    record_execution_event(
                        self.db,
                        existing,
                        "execution_queued",
                        job_id=job.id,
                        metadata={"request_id": existing.request_id, "status": existing.status, "reason_code": "MISSING_JOB_REPAIRED"},
                    )
                    self.db.commit()
                version = self.db.query(WorkflowVersion).filter_by(id=existing.workflow_version_id).one()
                return SubmittedExecution(execution=existing, job=job, workflow_version=version.version, created=False)
        try:
            execution = WorkflowExecutionService(self.db).enqueue_execution(
                tenant_id=tenant_id,
                workflow_id=workflow_id,
                trigger_type=trigger_type,
                idempotency_key=idempotency_key,
                correlation_id=correlation_id,
                request_id=request_id,
                payload=payload,
                workflow_version_id=workflow_version_id,
                commit=False,
            )
            self.db.flush()
            job = self.job_queue.enqueue(tenant_id=tenant_id, execution_id=execution.id)
            version = self.db.query(WorkflowVersion).filter_by(id=execution.workflow_version_id).one()
            record_execution_event(
                self.db,
                execution,
                "execution_queued",
                job_id=job.id,
                metadata={
                    "request_id": request_id,
                    "status": ExecutionStatus.QUEUED.value,
                    "parent_execution_id": parent_execution_id,
                },
            )
            self.db.add(AuditEvent(
                id=str(uuid4()),
                tenant_id=tenant_id,
                actor_id=None,
                event_type="trigger_received",
                entity_type="workflow",
                entity_id=workflow_id,
                event_metadata={
                    "workflow_id": workflow_id,
                    "workflow_version_id": execution.workflow_version_id,
                    "trigger_type": trigger_type,
                    "execution_id": execution.id,
                    "correlation_id": execution.correlation_id,
                },
            ))
            self.db.commit()
            self.db.refresh(execution)
            self.db.refresh(job)
            return SubmittedExecution(execution=execution, job=job, workflow_version=version.version)
        except IntegrityError:
            self.db.rollback()
            if normalized_key and allow_idempotent_replay:
                existing = WorkflowExecutionService(self.db).get_execution_by_idempotency_key(
                    tenant_id=tenant_id,
                    workflow_id=workflow_id,
                    idempotency_key=normalized_key,
                )
                if existing is not None:
                    job = self.job_queue.get_for_execution(execution_id=existing.id, tenant_id=tenant_id)
                    version = self.db.query(WorkflowVersion).filter_by(id=existing.workflow_version_id).one()
                    return SubmittedExecution(execution=existing, job=job, workflow_version=version.version, created=False)
            raise
        except Exception:
            self.db.rollback()
            raise

    def submit_retry(
        self,
        *,
        tenant_id: str,
        execution_id: str,
        request_id: str | None = None,
    ) -> SubmittedExecution:
        original = WorkflowExecutionService(self.db).get_execution_for_tenant(tenant_id, execution_id)
        if original.status not in {ExecutionStatus.FAILED.value, ExecutionStatus.CANCELLED.value, "COMPLETED"}:
            raise ValueError("EXECUTION_NOT_RETRYABLE")
        return self.submit(
            tenant_id=tenant_id,
            workflow_id=original.workflow_id,
            workflow_version_id=original.workflow_version_id,
            trigger_type=original.trigger_type,
            correlation_id=original.correlation_id,
            request_id=request_id or original.request_id,
            payload=original.payload,
            parent_execution_id=original.id,
        )

    def cancel(self, *, tenant_id: str, execution_id: str) -> WorkflowExecution:
        execution = (
            self.db.query(WorkflowExecution)
            .filter_by(id=execution_id)
            .with_for_update()
            .one_or_none()
        )
        if execution is None:
            raise ValueError("EXECUTION_NOT_FOUND")
        if execution.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        if execution.status not in {ExecutionStatus.QUEUED.value, ExecutionStatus.RUNNING.value, ExecutionStatus.WAITING_FOR_APPROVAL.value}:
            raise InvalidExecutionTransition(execution.status, ExecutionStatus.CANCELLED.value)

        job = (
            self.db.query(ExecutionJob)
            .filter_by(execution_id=execution.id, tenant_id=tenant_id)
            .with_for_update()
            .one_or_none()
        )
        if execution.status == ExecutionStatus.WAITING_FOR_APPROVAL.value and job is not None and job.status == "WAITING_FOR_APPROVAL":
            now = datetime.now(timezone.utc)
            for approval in self.db.query(Approval).filter_by(execution_id=execution.id, tenant_id=tenant_id, status="PENDING").with_for_update().all():
                approval.status = "CANCELLED"
                approval.resolved_at = now
                approval.resolution_reason = "Execution cancelled."
                self.db.add(AuditEvent(id=str(uuid4()), tenant_id=tenant_id, actor_id=None,
                    event_type="approval_cancelled", entity_type="approval", entity_id=approval.id,
                    event_metadata={"approval_id": approval.id, "execution_id": execution.id,
                                    "workflow_id": execution.workflow_id, "step_id": approval.step_id,
                                    "action_type": approval.action_type, "status": "CANCELLED",
                                    "correlation_id": approval.correlation_id}))
            for step in self.db.query(WorkflowStepExecution).filter_by(execution_id=execution.id, status="WAITING_FOR_APPROVAL").all():
                step.status = "CANCELLED"
                step.completed_at = now
            job.status = "CANCELLED"
            job.completed_at = now
            job.updated_at = now
            transition_execution(execution, ExecutionStatus.CANCELLED)
            record_execution_event(self.db, execution, "execution_cancelled", job_id=job.id,
                                   metadata={"status": "CANCELLED", "reason_code": "CANCELLED_DURING_APPROVAL"})
        elif execution.status == ExecutionStatus.QUEUED.value and (job is None or job.status == "QUEUED"):
            if job is not None:
                self.job_queue.cancel_queued(job=job)
            transition_execution(execution, ExecutionStatus.CANCELLED)
            record_execution_event(
                self.db,
                execution,
                "execution_cancelled",
                job_id=job.id if job else None,
                metadata={"status": ExecutionStatus.CANCELLED.value, "reason_code": "CANCELLED_BEFORE_CLAIM"},
            )
        elif execution.status == ExecutionStatus.RUNNING.value and job is not None and job.status == "RUNNING":
            if execution.cancel_requested_at is None:
                execution.cancel_requested_at = datetime.now(timezone.utc)
                record_execution_event(
                    self.db,
                    execution,
                    "execution_cancel_requested",
                    job_id=job.id if job else None,
                    metadata={"status": execution.status, "reason_code": "SAFE_BOUNDARY_CANCELLATION"},
                )
        else:
            raise ValueError("EXECUTION_NOT_CANCELLABLE")
        self.db.commit()
        self.db.refresh(execution)
        return execution
