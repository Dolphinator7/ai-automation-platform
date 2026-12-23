from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.actions.defaults import create_default_action_registry
from app.actions.registry import ActionRegistry, UnknownActionError
from app.config import settings
from app.models import AuditEvent, Credential, IntegrationConnection, Workflow, WorkflowVersion
from app.workflow_validation import WorkflowValidationError, validate_variable_references, validate_workflow_definition


class WorkflowService:
    def __init__(self, db: Session, action_registry: ActionRegistry | None = None):
        self.db = db
        self.action_registry = action_registry or create_default_action_registry()

    def get_workflow_for_tenant(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.db.query(Workflow).filter_by(id=workflow_id).one_or_none()
        if workflow is None:
            raise PermissionError("WORKFLOW_NOT_FOUND")
        if workflow.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return workflow

    def _locked_workflow_for_tenant(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.db.query(Workflow).filter_by(id=workflow_id).with_for_update().one_or_none()
        if workflow is None:
            raise PermissionError("WORKFLOW_NOT_FOUND")
        if workflow.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return workflow

    def list_workflows_for_tenant(self, tenant_id: str) -> list[Workflow]:
        return self.db.query(Workflow).filter_by(tenant_id=tenant_id).order_by(desc(Workflow.updated_at)).all()

    def duplicate_workflow(self, tenant_id: str, workflow_id: str, *, created_by: str) -> Workflow:
        source = self.get_workflow_for_tenant(tenant_id, workflow_id)
        if source.status == "ARCHIVED":
            raise WorkflowValidationError("Archived workflows cannot be duplicated.")
        source_version_id = source.published_version_id or source.current_version_id
        version = self.db.query(WorkflowVersion).filter_by(id=source_version_id, workflow_id=source.id).one_or_none()
        if version is None:
            raise WorkflowValidationError("Workflow has no version to duplicate.")
        return self.create_workflow(
            tenant_id=tenant_id,
            name=f"{version.name or source.name} (copy)",
            description=version.description,
            created_by=created_by,
            definition=deepcopy(version.definition),
        )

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
        validated = validate_workflow_definition(definition, validate_actions=False)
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
        version = WorkflowVersion(
            id=str(uuid4()),
            workflow_id=workflow.id,
            version=1,
            name=name,
            description=description,
            status="DRAFT",
            definition=validated,
            created_by=created_by,
        )
        self.db.add(version)
        workflow.current_version_id = version.id
        workflow.updated_at = datetime.now(timezone.utc)
        self._record_workflow_audit(workflow, "workflow_created", actor_id=created_by, version=version)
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
        name: str | None = None,
        description: str | None = None,
    ) -> WorkflowVersion:
        if not skip_check:
            workflow = self._locked_workflow_for_tenant(tenant_id, workflow_id)
        else:
            workflow = self.db.query(Workflow).filter_by(id=workflow_id).one()
        if workflow.status == "ARCHIVED":
            raise WorkflowValidationError("Archived workflows cannot be edited.")
        validated = validate_workflow_definition(definition, validate_actions=False)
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
            name=name if name is not None else workflow.name,
            description=description if description is not None else workflow.description,
            status="DRAFT",
            definition=validated,
            created_by=created_by,
        )
        self.db.add(workflow_version)
        self.db.flush()
        workflow.current_version_id = workflow_version.id
        workflow.name = workflow_version.name
        workflow.description = workflow_version.description
        workflow.status = "PUBLISHED" if workflow.published_version_id else "DRAFT"
        workflow.updated_at = datetime.now(timezone.utc)
        self._record_workflow_audit(workflow, "workflow_draft_created", actor_id=created_by, version=workflow_version)
        self.db.commit()
        self.db.refresh(workflow_version)
        return workflow_version

    def create_draft_from_published(self, tenant_id: str, workflow_id: str, *, created_by: str) -> WorkflowVersion:
        workflow = self._locked_workflow_for_tenant(tenant_id, workflow_id)
        if workflow.status == "ARCHIVED":
            raise WorkflowValidationError("Archived workflows cannot be edited.")
        current = self.db.query(WorkflowVersion).filter_by(id=workflow.current_version_id, workflow_id=workflow.id).one_or_none()
        if current is not None and current.status == "DRAFT":
            return current

        source_id = workflow.published_version_id or workflow.current_version_id
        source = self.db.query(WorkflowVersion).filter_by(id=source_id, workflow_id=workflow.id).one_or_none()
        if source is None:
            raise WorkflowValidationError("Workflow has no version to copy into a draft.")
        latest = (
            self.db.query(WorkflowVersion)
            .filter_by(workflow_id=workflow.id)
            .order_by(desc(WorkflowVersion.version))
            .first()
        )
        version = WorkflowVersion(
            id=str(uuid4()),
            workflow_id=workflow.id,
            version=(latest.version if latest else 0) + 1,
            name=source.name or workflow.name,
            description=source.description if source.name is not None else workflow.description,
            status="DRAFT",
            definition=deepcopy(source.definition),
            created_by=created_by,
        )
        self.db.add(version)
        workflow.current_version_id = version.id
        workflow.name = version.name
        workflow.description = version.description
        workflow.status = "PUBLISHED" if workflow.published_version_id else "DRAFT"
        workflow.updated_at = datetime.now(timezone.utc)
        self._record_workflow_audit(workflow, "workflow_draft_created", actor_id=created_by, version=version)
        self.db.commit()
        self.db.refresh(version)
        return version

    def update_draft(
        self,
        *,
        tenant_id: str,
        workflow_id: str,
        name: str,
        description: str | None,
        definition: dict,
        updated_by: str,
    ) -> WorkflowVersion:
        workflow = self._locked_workflow_for_tenant(tenant_id, workflow_id)
        if workflow.status == "ARCHIVED":
            raise WorkflowValidationError("Archived workflows cannot be edited.")
        draft = self.create_draft_from_published(tenant_id, workflow_id, created_by=updated_by)
        validated = validate_workflow_definition(definition, validate_actions=False)
        draft.name = name.strip()
        draft.description = description
        draft.definition = validated
        workflow.current_version_id = draft.id
        workflow.name = draft.name
        workflow.description = draft.description
        workflow.updated_at = datetime.now(timezone.utc)
        self._record_workflow_audit(workflow, "workflow_draft_updated", actor_id=updated_by, version=draft)
        self.db.commit()
        self.db.refresh(draft)
        return draft

    def validate_definition_for_tenant(self, tenant_id: str, definition: dict) -> list[dict[str, str]]:
        try:
            validate_workflow_definition(definition, validate_actions=False)
        except WorkflowValidationError as exc:
            return exc.errors

        errors = validate_variable_references(definition)
        signature = definition.get("trigger", {}).get("signature")
        if isinstance(signature, dict):
            signature_credential = (
                self.db.query(Credential)
                .filter_by(id=signature.get("credential_id"), tenant_id=tenant_id, status="ACTIVE")
                .one_or_none()
            )
            if signature_credential is None:
                errors.append({"code": "CREDENTIAL_UNAVAILABLE", "path": "trigger.signature.credential_id", "message": "The webhook signing credential is unavailable for this tenant."})
        for step_index, step in enumerate(definition["steps"]):
            action_type = step.get("action_type") or step.get("config", {}).get("action_type")
            if step["type"] == "action":
                if not isinstance(action_type, str) or not action_type:
                    errors.append({"code": "ACTION_TYPE_REQUIRED", "path": f"steps[{step_index}].action_type", "message": "Select a registered action type."})
                    continue
            elif self.action_registry.contains(step["type"]):
                action_type = step["type"]
            else:
                continue

            try:
                action = self.action_registry.resolve(action_type)
            except UnknownActionError:
                errors.append({"code": "ACTION_TYPE_UNKNOWN", "path": f"steps[{step_index}].action_type", "message": "The configured action type is not registered."})
                continue

            configured_version = step.get("action_version", action.version)
            if str(configured_version) != str(action.version):
                errors.append({"code": "ACTION_VERSION_UNSUPPORTED", "path": f"steps[{step_index}].action_version", "message": "The configured action version is not available."})

            action_config = dict(step.get("config", {}))
            action_config.pop("action_type", None)
            action_config.pop("action_version", None)
            try:
                parsed_input = action.input_schema.model_validate(action_config)
            except ValidationError as exc:
                for validation_error in exc.errors(include_url=False, include_context=False, include_input=False):
                    field_path = ".".join(str(part) for part in validation_error.get("loc", ()))
                    errors.append({
                        "code": "ACTION_INPUT_INVALID",
                        "path": f"steps[{step_index}].config.{field_path}".rstrip("."),
                        "message": "Action configuration is invalid or incomplete.",
                    })
                continue

            credential_id = getattr(parsed_input, "credential_id", None)
            if credential_id:
                credential = (
                    self.db.query(Credential)
                    .filter_by(id=credential_id, tenant_id=tenant_id, status="ACTIVE")
                    .with_for_update()
                    .one_or_none()
                )
                if credential is None:
                    errors.append({
                        "code": "CREDENTIAL_UNAVAILABLE",
                        "path": f"steps[{step_index}].config.credential_id",
                        "message": "The credential reference is unavailable for this tenant.",
                    })
                elif not settings.credential_encryption_keys:
                    errors.append({
                        "code": "CREDENTIAL_ENCRYPTION_UNAVAILABLE",
                        "path": f"steps[{step_index}].config.credential_id",
                        "message": "Credential encryption is not configured for action execution.",
                    })
            connection_id = getattr(parsed_input, "connection_id", None)
            if connection_id:
                expected_provider = action_type.split("_", 1)[0]
                connection = (
                    self.db.query(IntegrationConnection)
                    .join(Credential, Credential.id == IntegrationConnection.credential_id)
                    .filter(
                        IntegrationConnection.id == connection_id,
                        IntegrationConnection.tenant_id == tenant_id,
                        IntegrationConnection.provider == expected_provider,
                        IntegrationConnection.status == "ACTIVE",
                        Credential.status == "ACTIVE",
                    )
                    .one_or_none()
                )
                if connection is None:
                    errors.append({
                        "code": "INTEGRATION_CONNECTION_UNAVAILABLE",
                        "path": f"steps[{step_index}].config.connection_id",
                        "message": "The integration connection is unavailable for this tenant.",
                    })
        return errors

    def validate_current_version(self, tenant_id: str, workflow_id: str) -> dict:
        workflow = self.get_workflow_for_tenant(tenant_id, workflow_id)
        version = self.db.query(WorkflowVersion).filter_by(id=workflow.current_version_id, workflow_id=workflow.id).one_or_none()
        if version is None:
            errors = [{"code": "WORKFLOW_VERSION_UNAVAILABLE", "path": "version", "message": "Workflow has no version to validate."}]
            return {"valid": False, "errors": errors, "version": None}
        errors = self.validate_definition_for_tenant(tenant_id, version.definition)
        return {"valid": not errors, "errors": errors, "version": version.version}

    def publish_workflow(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self._locked_workflow_for_tenant(tenant_id, workflow_id)
        if workflow.status == "ARCHIVED":
            raise WorkflowValidationError("Archived workflows cannot be published.")
        version = self.db.query(WorkflowVersion).filter_by(id=workflow.current_version_id, workflow_id=workflow.id).with_for_update().one_or_none()
        if version is None:
            raise WorkflowValidationError("Workflow has no draft version to publish.")
        if version.status == "PUBLISHED" and workflow.published_version_id == version.id:
            return workflow
        if version.status != "DRAFT":
            raise WorkflowValidationError("Only a draft workflow version can be published.")

        errors = self.validate_definition_for_tenant(tenant_id, version.definition)
        if errors:
            raise WorkflowValidationError("Workflow validation failed.", errors)

        now = datetime.now(timezone.utc)
        previous = self.db.query(WorkflowVersion).filter_by(id=workflow.published_version_id, workflow_id=workflow.id).with_for_update().one_or_none()
        if previous is not None and previous.id != version.id:
            previous.status = "ARCHIVED"
            previous.archived_at = now
            self._record_workflow_audit(workflow, "workflow_version_archived", version=previous)
        version.status = "PUBLISHED"
        version.published_at = now
        workflow.published_version_id = version.id
        workflow.current_version_id = version.id
        workflow.name = version.name or workflow.name
        workflow.description = version.description
        workflow.status = "PUBLISHED"
        workflow.updated_at = now
        self._record_workflow_audit(workflow, "workflow_published", version=version)
        self.db.commit()
        self.db.refresh(workflow)
        return workflow

    def list_versions(self, tenant_id: str, workflow_id: str) -> list[WorkflowVersion]:
        workflow = self.get_workflow_for_tenant(tenant_id, workflow_id)
        return (
            self.db.query(WorkflowVersion)
            .filter_by(workflow_id=workflow.id)
            .order_by(WorkflowVersion.version.desc())
            .all()
        )

    def get_version(self, tenant_id: str, workflow_id: str, version_id: str) -> WorkflowVersion:
        workflow = self.get_workflow_for_tenant(tenant_id, workflow_id)
        version = self.db.query(WorkflowVersion).filter_by(id=version_id, workflow_id=workflow.id).one_or_none()
        if version is None:
            raise PermissionError("WORKFLOW_VERSION_NOT_FOUND")
        return version

    def archive_workflow(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self._locked_workflow_for_tenant(tenant_id, workflow_id)
        if workflow.status == "ARCHIVED":
            return workflow
        now = datetime.now(timezone.utc)
        version_ids = {workflow.current_version_id, workflow.published_version_id} - {None}
        for version in self.db.query(WorkflowVersion).filter(WorkflowVersion.id.in_(version_ids)).all():
            if version.status != "ARCHIVED":
                version.status = "ARCHIVED"
                version.archived_at = now
        workflow.status = "ARCHIVED"
        workflow.updated_at = now
        self._record_workflow_audit(workflow, "workflow_archived")
        self.db.commit()
        self.db.refresh(workflow)
        return workflow

    def activate_workflow(self, tenant_id: str, workflow_id: str) -> Workflow:
        return self.publish_workflow(tenant_id, workflow_id)

    def deactivate_workflow(self, tenant_id: str, workflow_id: str) -> Workflow:
        return self.archive_workflow(tenant_id, workflow_id)

    def _record_workflow_audit(
        self,
        workflow: Workflow,
        event_type: str,
        *,
        actor_id: str | None = None,
        version: WorkflowVersion | None = None,
    ) -> None:
        metadata = {"workflow_id": workflow.id, "status": workflow.status}
        if version is not None:
            metadata.update({"version_id": version.id, "version_number": version.version, "version_status": version.status})
        self.db.add(
            AuditEvent(
                id=str(uuid4()),
                tenant_id=workflow.tenant_id,
                actor_id=actor_id,
                event_type=event_type,
                entity_type="workflow",
                entity_id=workflow.id,
                event_metadata=metadata,
                created_at=datetime.now(timezone.utc),
            )
        )
