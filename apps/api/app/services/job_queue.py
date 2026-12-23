from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Protocol
from uuid import uuid4

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import ExecutionJob, WorkflowExecution
from app.services.execution_events import record_execution_event
from app.services.execution_state import ExecutionStatus, is_terminal_execution_status, transition_execution


class JobOwnershipError(ValueError):
    pass


class JobQueue(Protocol):
    def enqueue(self, *, tenant_id: str, execution_id: str) -> ExecutionJob: ...

    def get_for_execution(self, *, execution_id: str, tenant_id: str | None = None) -> ExecutionJob | None: ...

    def claim(self, *, worker_id: str, lease_seconds: int) -> ExecutionJob | None: ...

    def renew_lease(self, *, job_id: str, worker_id: str) -> bool: ...

    def acknowledge(self, *, job_id: str, worker_id: str, status: str, error_code: str | None = None) -> ExecutionJob: ...

    def retry(
        self,
        *,
        job_id: str,
        worker_id: str,
        error_code: str,
        max_attempts: int,
        base_delay_seconds: float,
        max_delay_seconds: float,
    ) -> bool: ...

    def recover_stale(self, *, lease_seconds: int, max_attempts: int) -> int: ...

    def cancel_queued(self, *, job: ExecutionJob) -> None: ...


class DatabaseJobQueue:
    def __init__(self, db: Session):
        self.db = db

    def enqueue(self, *, tenant_id: str, execution_id: str) -> ExecutionJob:
        existing = self.db.query(ExecutionJob).filter_by(execution_id=execution_id).one_or_none()
        if existing is not None:
            if existing.tenant_id != tenant_id:
                raise PermissionError("TENANT_SCOPE_VIOLATION")
            return existing
        job = ExecutionJob(
            id=str(uuid4()),
            tenant_id=tenant_id,
            execution_id=execution_id,
            status="QUEUED",
            attempts=0,
            available_at=datetime.now(timezone.utc),
        )
        self.db.add(job)
        self.db.flush()
        return job

    def get(self, *, job_id: str, tenant_id: str | None = None) -> ExecutionJob | None:
        query = self.db.query(ExecutionJob).filter_by(id=job_id)
        if tenant_id is not None:
            query = query.filter_by(tenant_id=tenant_id)
        return query.one_or_none()

    def get_for_execution(self, *, execution_id: str, tenant_id: str | None = None) -> ExecutionJob | None:
        query = self.db.query(ExecutionJob).filter_by(execution_id=execution_id)
        if tenant_id is not None:
            query = query.filter_by(tenant_id=tenant_id)
        return query.one_or_none()

    def claim(self, *, worker_id: str, lease_seconds: int = 900) -> ExecutionJob | None:
        now = datetime.now(timezone.utc)
        try:
            candidate = (
                self.db.query(ExecutionJob)
                .filter(ExecutionJob.status == "QUEUED", ExecutionJob.available_at <= now)
                .order_by(ExecutionJob.available_at.asc(), ExecutionJob.created_at.asc())
                .with_for_update(skip_locked=True)
                .first()
            )
            if candidate is None:
                self.db.rollback()
                return None
            claimed = (
                self.db.query(ExecutionJob)
                .filter(ExecutionJob.id == candidate.id, ExecutionJob.status == "QUEUED", ExecutionJob.available_at <= now)
                .update(
                    {
                        ExecutionJob.status: "RUNNING",
                        ExecutionJob.locked_at: now,
                        ExecutionJob.locked_by: worker_id,
                        ExecutionJob.attempts: ExecutionJob.attempts + 1,
                        ExecutionJob.updated_at: now,
                    },
                    synchronize_session=False,
                )
            )
            if claimed != 1:
                self.db.rollback()
                return None
            self.db.commit()
            self.db.expire(candidate)
            return self.db.query(ExecutionJob).filter_by(id=candidate.id).populate_existing().one()
        except OperationalError:
            self.db.rollback()
            return None

    def renew_lease(self, *, job_id: str, worker_id: str) -> bool:
        now = datetime.now(timezone.utc)
        try:
            updated = (
                self.db.query(ExecutionJob)
                .filter_by(id=job_id, status="RUNNING", locked_by=worker_id)
                .update(
                    {ExecutionJob.locked_at: now, ExecutionJob.updated_at: now},
                    synchronize_session=False,
                )
            )
            self.db.commit()
            return updated == 1
        except OperationalError:
            self.db.rollback()
            return False

    def acknowledge(
        self,
        *,
        job_id: str,
        worker_id: str,
        status: str,
        error_code: str | None = None,
    ) -> ExecutionJob:
        if status not in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            raise ValueError("JOB_STATUS_INVALID")
        job = self._owned_running_job(job_id, worker_id)
        now = datetime.now(timezone.utc)
        job.status = status
        job.last_error = self._safe_error_code(error_code) if error_code else None
        job.completed_at = now
        job.locked_at = None
        job.locked_by = None
        job.updated_at = now
        self.db.commit()
        self.db.refresh(job)
        return job

    def retry(
        self,
        *,
        job_id: str,
        worker_id: str,
        error_code: str,
        max_attempts: int = 3,
        base_delay_seconds: float = 1.0,
        max_delay_seconds: float = 30.0,
    ) -> bool:
        job = self._owned_running_job(job_id, worker_id)
        execution = self.db.query(WorkflowExecution).filter_by(id=job.execution_id, tenant_id=job.tenant_id).one()
        now = datetime.now(timezone.utc)
        safe_error = self._safe_error_code(error_code)
        if is_terminal_execution_status(execution.status):
            job.status = self._job_status_for_execution(execution.status)
            job.completed_at = now
            job.locked_at = None
            job.locked_by = None
            job.updated_at = now
            self.db.commit()
            return False
        if job.attempts >= max_attempts:
            job.status = "FAILED"
            job.completed_at = now
            job.last_error = safe_error
            if execution.status in {ExecutionStatus.QUEUED.value, ExecutionStatus.RUNNING.value}:
                transition_execution(execution, ExecutionStatus.FAILED)
                execution.error_code = "WORKER_RETRIES_EXHAUSTED"
                execution.error_message = "Workflow execution could not be completed by a worker."
            record_execution_event(
                self.db,
                execution,
                "execution_failed",
                job_id=job.id,
                metadata={"error_code": "WORKER_RETRIES_EXHAUSTED", "attempt": job.attempts},
            )
            self.db.commit()
            return False

        delay = min(base_delay_seconds * (2 ** max(job.attempts - 1, 0)), max_delay_seconds)
        job.status = "QUEUED"
        execution.retry_count = max(execution.retry_count, job.attempts - 1)
        job.available_at = now + timedelta(seconds=delay)
        job.locked_at = None
        job.locked_by = None
        job.last_error = safe_error
        job.updated_at = now
        record_execution_event(
            self.db,
            execution,
            "retry_scheduled",
            job_id=job.id,
            metadata={"error_code": safe_error, "attempt": job.attempts, "reason_code": "TRANSIENT_WORKER_FAILURE"},
        )
        self.db.commit()
        return True

    def recover_stale(self, *, lease_seconds: int = 900, max_attempts: int = 3) -> int:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=lease_seconds)
        stale_jobs = (
            self.db.query(ExecutionJob)
            .filter(ExecutionJob.status == "RUNNING", ExecutionJob.locked_at < cutoff)
            .with_for_update(skip_locked=True)
            .all()
        )
        recovered = 0
        for job in stale_jobs:
            execution = self.db.query(WorkflowExecution).filter_by(id=job.execution_id, tenant_id=job.tenant_id).one()
            job.locked_at = None
            job.locked_by = None
            job.updated_at = now
            if job.attempts >= max_attempts:
                job.status = "FAILED"
                job.completed_at = now
                job.last_error = "WORKER_LEASE_EXPIRED"
                if is_terminal_execution_status(execution.status):
                    job.status = self._job_status_for_execution(execution.status)
                    job.last_error = execution.error_code
                    event_type = None
                    metadata = {}
                else:
                    if execution.status in {ExecutionStatus.QUEUED.value, ExecutionStatus.RUNNING.value}:
                        transition_execution(execution, ExecutionStatus.FAILED)
                        execution.error_code = "WORKER_LEASE_EXPIRED"
                        execution.error_message = "Workflow worker lease expired too many times."
                    event_type = "execution_failed"
                    metadata = {"error_code": "WORKER_LEASE_EXPIRED", "attempt": job.attempts}
            else:
                job.status = "QUEUED"
                execution.retry_count = max(execution.retry_count, job.attempts - 1)
                job.available_at = now
                job.last_error = "WORKER_LEASE_EXPIRED"
                event_type = "retry_scheduled"
                metadata = {"error_code": "WORKER_LEASE_EXPIRED", "attempt": job.attempts, "reason_code": "STALE_JOB_RECOVERED"}
            if event_type:
                record_execution_event(self.db, execution, event_type, job_id=job.id, metadata=metadata)
            recovered += 1
        self.db.commit()
        return recovered

    def cancel_queued(self, *, job: ExecutionJob) -> None:
        if job.status != "QUEUED":
            raise ValueError("JOB_NOT_CANCELLABLE")
        now = datetime.now(timezone.utc)
        job.status = "CANCELLED"
        job.completed_at = now
        job.updated_at = now
        job.last_error = None

    def _owned_running_job(self, job_id: str, worker_id: str) -> ExecutionJob:
        job = self.db.query(ExecutionJob).filter_by(id=job_id).with_for_update().one_or_none()
        if job is None or job.status != "RUNNING" or job.locked_by != worker_id:
            raise JobOwnershipError("JOB_OWNERSHIP_REQUIRED")
        return job

    @staticmethod
    def _job_status_for_execution(status: str) -> str:
        if status in {ExecutionStatus.SUCCEEDED.value, "COMPLETED"}:
            return "SUCCEEDED"
        if status == ExecutionStatus.CANCELLED.value:
            return "CANCELLED"
        return "FAILED"

    @staticmethod
    def _safe_error_code(error_code: str) -> str:
        return error_code[:255] if re.fullmatch(r"[A-Za-z0-9_.:-]{1,255}", error_code) else "WORKER_ERROR"