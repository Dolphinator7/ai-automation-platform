from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import WorkflowVersion
from app.services.execution_submission import ExecutionSubmissionService, SubmittedExecution
from app.services.workflow_service import WorkflowService
from app.triggers.base import TriggerRegistry


class ManualTriggerService:
    def __init__(self, db: Session, trigger_registry: TriggerRegistry | None = None):
        self.db = db
        self.trigger_registry = trigger_registry or TriggerRegistry()

    def submit(
        self,
        *,
        tenant_id: str,
        workflow_id: str,
        payload: dict | list | None,
        correlation_id: str,
        request_id: str | None,
        idempotency_key: str | None,
    ) -> SubmittedExecution:
        workflow = WorkflowService(self.db).get_workflow_for_tenant(tenant_id, workflow_id)
        if workflow.status != "PUBLISHED" or not workflow.published_version_id:
            raise ValueError("WORKFLOW_NOT_PUBLISHED")
        version = self.db.query(WorkflowVersion).filter_by(id=workflow.published_version_id, workflow_id=workflow.id, status="PUBLISHED").one_or_none()
        if version is None:
            raise ValueError("WORKFLOW_VERSION_UNAVAILABLE")
        trigger = (version.definition or {}).get("trigger", {})
        if trigger.get("type") != "manual":
            raise ValueError("TRIGGER_TYPE_MISMATCH")
        event = self.trigger_registry.normalize("manual", payload or {}, correlation_id)
        return ExecutionSubmissionService(self.db).submit(
            tenant_id=tenant_id,
            workflow_id=workflow.id,
            workflow_version_id=version.id,
            trigger_type=event.trigger_type,
            idempotency_key=idempotency_key,
            correlation_id=event.correlation_id,
            request_id=request_id,
            payload=event.payload,
            allow_idempotent_replay=True,
        )
