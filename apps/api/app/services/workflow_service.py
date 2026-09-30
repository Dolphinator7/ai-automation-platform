from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.models import Workflow, WorkflowVersion
from app.workflow_validation import WorkflowValidationError, validate_workflow_definition


class WorkflowService:
    def __init__(self, db: Session):
        self.db = db

    def get_workflow_for_tenant(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.db.query(Workflow).filter_by(id=workflow_id).one_or_none()
        if workflow is None:
            raise PermissionError("WORKFLOW_NOT_FOUND")
        if workflow.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return workflow

    def list_workflows_for_tenant(self, tenant_id: str) -> list[Workflow]:
        return self.db.query(Workflow).filter_by(tenant_id=tenant_id).order_by(desc(Workflow.updated_at)).all()

    def get_workflow(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.get_workflow_for_tenant(tenant_id, workflow_id)
        return workflow

    def create_workflow(
        self,
        *,
        tenant_id: str,
        name: str,
        description: str | None,
        created_by: str,
        definition: dict,
    ) -> Workflow:
        validated = validate_workflow_definition(definition)
        workflow = Workflow(
            id=str(uuid4()),
            tenant_id=tenant_id,
            name=name,
            description=description,
            status="DRAFT",
            created_by=created_by,
        )
        self.db.add(workflow)
        self.db.flush()

        version = self.create_version(
            workflow_id=workflow.id,
            tenant_id=tenant_id,
            created_by=created_by,
            definition=validated,
            skip_check=True,
        )
        workflow.current_version_id = version.id
        workflow.updated_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(workflow)
        return workflow

    def create_version(
        self,
        *,
        workflow_id: str,
        tenant_id: str,
        created_by: str,
        definition: dict,
        skip_check: bool = False,
    ) -> WorkflowVersion:
        if not skip_check:
            workflow = self.get_workflow_for_tenant(tenant_id, workflow_id)
        else:
            workflow = self.db.query(Workflow).filter_by(id=workflow_id).one()
        validated = validate_workflow_definition(definition)
        latest = (
            self.db.query(WorkflowVersion)
            .filter_by(workflow_id=workflow_id)
            .order_by(desc(WorkflowVersion.version))
            .first()
        )
        version_number = (latest.version if latest else 0) + 1
        workflow_version = WorkflowVersion(
            id=str(uuid4()),
            workflow_id=workflow_id,
            version=version_number,
            definition=validated,
            created_by=created_by,
        )
        self.db.add(workflow_version)
        self.db.flush()
        workflow.current_version_id = workflow_version.id
        workflow.status = "DRAFT"
        workflow.updated_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(workflow_version)
        return workflow_version

    def activate_workflow(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.get_workflow_for_tenant(tenant_id, workflow_id)
        if workflow.current_version_id is None:
            raise WorkflowValidationError("Workflow has no current version and cannot be activated.")
        workflow.status = "ACTIVE"
        workflow.updated_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(workflow)
        return workflow

    def deactivate_workflow(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.get_workflow_for_tenant(tenant_id, workflow_id)
        workflow.status = "INACTIVE"
        workflow.updated_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(workflow)
        return workflow
