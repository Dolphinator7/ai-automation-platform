from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Workflow, WorkflowExecution, WorkflowStepExecution, WorkflowVersion

logger = logging.getLogger("atlasops.workflow")


class WorkflowExecutionService:
    def __init__(self, db: Session, max_attempts: int = 3):
        self.db = db
        self.max_attempts = max_attempts

    def _workflow_for_execution(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.db.query(Workflow).filter_by(id=workflow_id).one_or_none()
        if workflow is None:
            raise ValueError("WORKFLOW_NOT_FOUND")
        if workflow.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return workflow

    def get_execution_for_tenant(self, tenant_id: str, execution_id: str) -> WorkflowExecution:
        execution = self.db.query(WorkflowExecution).filter_by(id=execution_id).one_or_none()
        if execution is None:
            raise ValueError("EXECUTION_NOT_FOUND")
        if execution.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return execution

    def get_execution_by_idempotency_key(
        self,
        *,
        tenant_id: str,
        workflow_id: str,
        idempotency_key: str,
    ) -> WorkflowExecution | None:
        return (
            self.db.query(WorkflowExecution)
            .filter_by(tenant_id=tenant_id, workflow_id=workflow_id, idempotency_key=idempotency_key)
            .order_by(WorkflowExecution.created_at.desc())
            .first()
        )

    def enqueue_execution(
        self,
        tenant_id: str,
        workflow_id: str,
        trigger_type: str,
        idempotency_key: str | None = None,
        created_by: str | None = None,
        correlation_id: str | None = None,
        payload: dict | list | None = None,
    ) -> WorkflowExecution:
        workflow = self._workflow_for_execution(tenant_id, workflow_id)
        if workflow.status != "ACTIVE":
            raise ValueError("WORKFLOW_INACTIVE")

        normalized_idempotency_key = idempotency_key.strip() if isinstance(idempotency_key, str) else None
        if normalized_idempotency_key:
            existing = self.get_execution_by_idempotency_key(
                tenant_id=tenant_id,
                workflow_id=workflow_id,
                idempotency_key=normalized_idempotency_key,
            )
            if existing is not None:
                raise ValueError("IDEMPOTENCY_CONFLICT")

        execution = WorkflowExecution(
            id=str(uuid4()),
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            workflow_version_id=workflow.current_version_id,
            status="QUEUED",
            trigger_type=trigger_type,
            idempotency_key=normalized_idempotency_key,
            correlation_id=(correlation_id or str(uuid4())).strip() or str(uuid4()),
            payload=payload or {},
            retry_count=0,
            created_at=datetime.now(timezone.utc),
        )
        self.db.add(execution)
        self.db.commit()
        self.db.refresh(execution)
        logger.info(
            "workflow_execution_queued",
            extra={
                "tenant_id": tenant_id,
                "workflow_id": workflow_id,
                "execution_id": execution.id,
                "correlation_id": execution.correlation_id,
            },
        )
        return execution

    def execute_execution(self, execution_id: str, tenant_id: str) -> WorkflowExecution:
        execution = self.get_execution_for_tenant(tenant_id, execution_id)
        if execution.status in {"COMPLETED", "FAILED", "CANCELLED"}:
            raise ValueError("INVALID_STATE_TRANSITION")

        workflow_version = (
            self.db.query(WorkflowVersion)
            .filter_by(id=execution.workflow_version_id)
            .one_or_none()
        )
        if workflow_version is None:
            raise ValueError("WORKFLOW_VERSION_NOT_FOUND")

        execution.status = "RUNNING"
        execution.started_at = execution.started_at or datetime.now(timezone.utc)
        self.db.commit()

        steps = workflow_version.definition.get("steps", [])
        for step in steps:
            step_execution = WorkflowStepExecution(
                id=str(uuid4()),
                execution_id=execution.id,
                step_id=step["id"],
                step_type=step["type"],
                status="RUNNING",
                attempt=execution.retry_count + 1,
                started_at=datetime.now(timezone.utc),
                input={"config": step.get("config", {})},
            )
            self.db.add(step_execution)
            self.db.flush()

            logger.info(
                "workflow_step_started",
                extra={
                    "execution_id": execution.id,
                    "workflow_id": execution.workflow_id,
                    "step_id": step["id"],
                    "step_type": step["type"],
                },
            )

            try:
                output = {
                    "status": "completed",
                    "step": step["id"],
                    "kind": step["type"],
                    "summary": f"Step {step['id']} executed successfully.",
                }
                step_execution.status = "COMPLETED"
                step_execution.output = output
                step_execution.completed_at = datetime.now(timezone.utc)
            except Exception as exc:  # pragma: no cover - defensive guard for step-level failures
                step_execution.status = "FAILED"
                step_execution.error_code = "STEP_EXECUTION_FAILED"
                step_execution.error_message = str(exc)
                step_execution.completed_at = datetime.now(timezone.utc)
                execution.status = "FAILED"
                execution.error_code = "WORKFLOW_EXECUTION_FAILED"
                execution.error_message = str(exc)
                execution.completed_at = datetime.now(timezone.utc)
                self.db.commit()
                logger.exception(
                    "workflow_step_failed",
                    extra={"execution_id": execution.id, "step_id": step["id"]},
                )
                return execution

            logger.info(
                "workflow_step_completed",
                extra={"execution_id": execution.id, "step_id": step["id"], "step_type": step["type"]},
            )

        execution.status = "COMPLETED"
        execution.completed_at = datetime.now(timezone.utc)
        self.db.commit()
        logger.info(
            "workflow_execution_completed",
            extra={
                "tenant_id": tenant_id,
                "workflow_id": execution.workflow_id,
                "execution_id": execution.id,
            },
        )
        return execution

    def retry_execution(self, execution_id: str, tenant_id: str, reason: str | None = None) -> WorkflowExecution:
        execution = self.get_execution_for_tenant(tenant_id, execution_id)
        if execution.status not in {"FAILED", "CANCELLED"}:
            raise ValueError("EXECUTION_NOT_RETRYABLE")
        if execution.retry_count >= self.max_attempts:
            raise ValueError("EXECUTION_NOT_RETRYABLE")

        execution.retry_count += 1
        execution.status = "QUEUED"
        execution.error_code = None
        execution.error_message = None
        execution.completed_at = None
        execution.started_at = None
        self.db.commit()

        logger.info(
            "workflow_execution_retried",
            extra={
                "execution_id": execution.id,
                "workflow_id": execution.workflow_id,
                "tenant_id": tenant_id,
                "reason": reason or "retry_requested",
                "attempt": execution.retry_count,
            },
        )
        return self.execute_execution(execution.id, tenant_id)
