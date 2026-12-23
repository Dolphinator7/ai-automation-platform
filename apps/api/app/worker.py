from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
from datetime import datetime, timezone
from contextlib import contextmanager
from typing import Callable
from uuid import uuid4

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.actions.registry import ActionRegistry
from app.database import SessionLocal
from app.config import settings
from app.models import WorkflowExecution, WorkflowStepExecution, WorkerHeartbeat
from app.services.credential_service import CredentialService
from app.services.execution_events import log_execution_event, record_execution_event
from app.services.execution_state import (
    ExecutionStatus,
    is_terminal_execution_status,
    transition_execution,
)
from app.services.job_queue import DatabaseJobQueue
from app.services.approval_service import ApprovalService
from app.services.error_events import record_execution_error
from app.services.workflow_execution import WorkflowExecutionService

class ExecutionWorker:
    def __init__(
        self,
        session_factory: sessionmaker[Session] = SessionLocal,
        *,
        worker_id: str | None = None,
        lease_seconds: int = 900,
        max_attempts: int = 3,
        retry_base_delay_seconds: float = 1.0,
        retry_max_delay_seconds: float = 30.0,
        action_registry_factory: Callable[[Session], ActionRegistry] | None = None,
        evaluation_service_factory: Callable[[Session], object] | None = None,
    ):
        self.session_factory = session_factory
        self.worker_id = worker_id or os.getenv("ATLASOPS_WORKER_ID") or f"{socket.gethostname()}-{uuid4().hex[:8]}"
        self.lease_seconds = max(30, lease_seconds)
        self.max_attempts = max(1, max_attempts)
        self.retry_base_delay_seconds = max(0.1, retry_base_delay_seconds)
        self.retry_max_delay_seconds = max(self.retry_base_delay_seconds, retry_max_delay_seconds)
        self.action_registry_factory = action_registry_factory
        self.evaluation_service_factory = evaluation_service_factory
        self._last_heartbeat_monotonic = 0.0

    def run_once(self) -> bool:
        self._heartbeat()
        with self.session_factory() as db:
            ApprovalService(db).expire_due()
            queue = DatabaseJobQueue(db)
            queue.recover_stale(lease_seconds=self.lease_seconds, max_attempts=self.max_attempts)
            job = queue.claim(worker_id=self.worker_id, lease_seconds=self.lease_seconds)
            if job is None:
                from app.services.evaluation_service import EvaluationService

                evaluation_service = self.evaluation_service_factory(db) if self.evaluation_service_factory else EvaluationService(db)
                did_work = evaluation_service.run_next(worker_id=self.worker_id)
                if did_work:
                    self._heartbeat(success=True)
                return did_work
            execution = db.query(WorkflowExecution).filter_by(id=job.execution_id, tenant_id=job.tenant_id).one_or_none()
            if execution is None:
                queue.acknowledge(job_id=job.id, worker_id=self.worker_id, status="FAILED", error_code="EXECUTION_NOT_FOUND")
                self._heartbeat(failure=True, active_jobs=0)
                return True

            record_execution_event(
                db,
                execution,
                "execution_claimed",
                job_id=job.id,
                metadata={"request_id": execution.request_id, "worker_id": self.worker_id, "attempt": job.attempts},
            )
            db.commit()
            self._heartbeat(active_jobs=1, active_job_id=job.id, force=True)

            if is_terminal_execution_status(execution.status):
                queue.acknowledge(
                    job_id=job.id,
                    worker_id=self.worker_id,
                    status=self._job_terminal_status(execution.status),
                    error_code=execution.error_code,
                )
                self._heartbeat(active_jobs=0)
                return True

            try:
                with self._lease_heartbeat(job.id):
                    final_execution = WorkflowExecutionService(
                        db,
                        credential_provider=CredentialService(db),
                        action_registry=self.action_registry_factory(db) if self.action_registry_factory else None,
                    ).execute_execution(
                        execution.id,
                        execution.tenant_id,
                        success_status=ExecutionStatus.SUCCEEDED.value,
                        job_id=job.id,
                        worker_id=self.worker_id,
                        defer_retryable_action_failures=True,
                    )
            except Exception as exc:
                db.rollback()
                if self._is_retryable_infrastructure_error(exc):
                    self._retry_job(job_id=job.id, error_code=self._safe_error_code(exc))
                else:
                    self._fail_job(job_id=job.id, error_code=self._safe_error_code(exc))
                return True

            queue = DatabaseJobQueue(db)
            if final_execution.status == ExecutionStatus.WAITING_FOR_APPROVAL.value:
                self._heartbeat(active_jobs=0)
                return True
            if final_execution.status == ExecutionStatus.RUNNING.value:
                latest_step = (
                    db.query(WorkflowStepExecution)
                    .filter_by(execution_id=final_execution.id, status="FAILED")
                    .order_by(WorkflowStepExecution.started_at.desc())
                    .first()
                )
                if latest_step and (latest_step.action_metadata or {}).get("retryable"):
                    queue.retry(
                        job_id=job.id,
                        worker_id=self.worker_id,
                        error_code=final_execution.error_code or "HTTP_REQUEST_FAILED",
                        max_attempts=self.max_attempts,
                        base_delay_seconds=self.retry_base_delay_seconds,
                        max_delay_seconds=self.retry_max_delay_seconds,
                    )
                    self._heartbeat(failure=True, active_jobs=0)
                    return True
            queue.acknowledge(
                job_id=job.id,
                worker_id=self.worker_id,
                status=self._job_terminal_status(final_execution.status),
                error_code=final_execution.error_code,
            )
            if final_execution.status == ExecutionStatus.FAILED.value and final_execution.error_code:
                record_execution_error(db, final_execution, final_execution.error_code)
                db.commit()
            log_execution_event(
                "worker_job_acknowledged",
                request_id=final_execution.request_id,
                execution_id=final_execution.id,
                workflow_id=final_execution.workflow_id,
                tenant_id=final_execution.tenant_id,
                correlation_id=final_execution.correlation_id,
                job_id=job.id,
                worker_id=self.worker_id,
                status=final_execution.status,
            )
            self._heartbeat(success=final_execution.status in {ExecutionStatus.SUCCEEDED.value, "COMPLETED"}, failure=final_execution.status == ExecutionStatus.FAILED.value, active_jobs=0)
            return True

    def _heartbeat(self, *, success: bool = False, failure: bool = False, active_jobs: int = 0, active_job_id: str | None = None, force: bool = False) -> None:
        now_mono = time.monotonic()
        interval = settings.worker_heartbeat_interval_seconds
        if not force and not success and not failure and now_mono - self._last_heartbeat_monotonic < interval:
            return
        now = datetime.now(timezone.utc)
        try:
            with self.session_factory() as db:
                row = db.query(WorkerHeartbeat).filter_by(worker_id=self.worker_id).with_for_update().one_or_none()
                if row is None:
                    row = WorkerHeartbeat(worker_id=self.worker_id, status="HEALTHY", started_at=now, last_heartbeat_at=now, current_job_count=active_jobs, current_job_id=active_job_id, updated_at=now)
                    db.add(row)
                row.status = "HEALTHY"
                row.started_at = row.started_at or now
                row.last_heartbeat_at = now
                row.current_job_count = active_jobs
                row.current_job_id = active_job_id
                row.updated_at = now
                if success: row.last_successful_job_at = now
                if failure: row.last_failure_at = now
                db.commit()
            self._last_heartbeat_monotonic = now_mono
        except Exception:
            log_execution_event("worker_heartbeat_failed", worker_id=self.worker_id, error_code="WORKER_HEARTBEAT_FAILED")

    @contextmanager
    def _lease_heartbeat(self, job_id: str):
        stopping = threading.Event()
        interval = max(1.0, min(float(settings.worker_heartbeat_interval_seconds), self.lease_seconds / 3))

        def renew() -> None:
            while not stopping.wait(interval):
                with self.session_factory() as heartbeat_session:
                    renewed = DatabaseJobQueue(heartbeat_session).renew_lease(job_id=job_id, worker_id=self.worker_id)
                    if renewed:
                        now = datetime.now(timezone.utc)
                        row = heartbeat_session.query(WorkerHeartbeat).filter_by(worker_id=self.worker_id).with_for_update().one_or_none()
                        if row is not None:
                            row.last_heartbeat_at = now
                            row.updated_at = now
                            row.current_job_count = 1
                            row.current_job_id = job_id
                            heartbeat_session.commit()
                if not renewed:
                    log_execution_event(
                        "worker_lease_lost",
                        worker_id=self.worker_id,
                        job_id=job_id,
                        error_code="WORKER_LEASE_LOST",
                    )
                    return

        heartbeat = threading.Thread(target=renew, name=f"lease-{job_id[:8]}", daemon=True)
        heartbeat.start()
        try:
            yield
        finally:
            stopping.set()
            heartbeat.join(timeout=interval + 1)

    def _retry_job(self, *, job_id: str, error_code: str) -> None:
        with self.session_factory() as db:
            queue = DatabaseJobQueue(db)
            queue.retry(
                job_id=job_id,
                worker_id=self.worker_id,
                error_code=error_code,
                max_attempts=self.max_attempts,
                base_delay_seconds=self.retry_base_delay_seconds,
                max_delay_seconds=self.retry_max_delay_seconds,
            )
            job = queue.get(job_id=job_id)
            execution = db.query(WorkflowExecution).filter_by(id=job.execution_id, tenant_id=job.tenant_id).one_or_none() if job else None
            if execution:
                record_execution_error(db, execution, error_code, retryable=True)
                db.commit()
        self._heartbeat(failure=True, active_jobs=0)

    def _fail_job(self, *, job_id: str, error_code: str) -> None:
        with self.session_factory() as db:
            queue = DatabaseJobQueue(db)
            job = queue.get(job_id=job_id)
            if job is None or job.status != "RUNNING" or job.locked_by != self.worker_id:
                return
            execution = db.query(WorkflowExecution).filter_by(id=job.execution_id, tenant_id=job.tenant_id).one_or_none()
            if execution is not None and execution.status in {ExecutionStatus.QUEUED.value, ExecutionStatus.RUNNING.value}:
                transition_execution(execution, ExecutionStatus.FAILED)
                execution.error_code = error_code
                execution.error_message = "Workflow worker failed safely."
                record_execution_event(
                    db,
                    execution,
                    "execution_failed",
                    job_id=job.id,
                    metadata={"worker_id": self.worker_id, "error_code": error_code},
                )
                record_execution_error(db, execution, error_code)
            queue.acknowledge(job_id=job.id, worker_id=self.worker_id, status="FAILED", error_code=error_code)
        self._heartbeat(failure=True, active_jobs=0)

    @staticmethod
    def _is_retryable_infrastructure_error(error: Exception) -> bool:
        return isinstance(error, (OperationalError, TimeoutError, ConnectionError))

    @staticmethod
    def _safe_error_code(error: Exception) -> str:
        if isinstance(error, OperationalError):
            return "WORKER_DATABASE_TRANSIENT"
        if isinstance(error, TimeoutError):
            return "WORKER_TIMEOUT"
        if isinstance(error, ConnectionError):
            return "WORKER_CONNECTION_TRANSIENT"
        return "WORKER_EXECUTION_ERROR"

    @staticmethod
    def _job_terminal_status(execution_status: str) -> str:
        if execution_status in {ExecutionStatus.SUCCEEDED.value, "COMPLETED"}:
            return "SUCCEEDED"
        if execution_status == ExecutionStatus.CANCELLED.value:
            return "CANCELLED"
        return "FAILED"


def run_worker(
    worker: ExecutionWorker | None = None,
    *,
    polling_interval_seconds: float = 1.0,
    stop_event: threading.Event | None = None,
) -> None:
    worker = worker or ExecutionWorker()
    stop = stop_event or threading.Event()

    def request_shutdown(_signum: int, _frame: object) -> None:
        stop.set()

    previous_handlers: dict[int, object] = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_shutdown)
    log_execution_event("worker_started", worker_id=worker.worker_id)
    try:
        while not stop.is_set():
            try:
                did_work = worker.run_once()
            except Exception:
                log_execution_event("worker_poll_failed", worker_id=worker.worker_id, error_code="WORKER_POLL_ERROR")
                did_work = False
            if not did_work:
                stop.wait(max(0.05, polling_interval_seconds))
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        log_execution_event("worker_stopped", worker_id=worker.worker_id)


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    worker = ExecutionWorker(
        lease_seconds=settings.worker_lease_seconds,
        max_attempts=settings.worker_max_attempts,
        retry_base_delay_seconds=settings.worker_retry_base_delay_seconds,
        retry_max_delay_seconds=settings.worker_retry_max_delay_seconds,
    )
    run_worker(worker, polling_interval_seconds=settings.worker_poll_interval_seconds)


if __name__ == "__main__":
    main()
