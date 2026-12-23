from __future__ import annotations

from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.config import settings
from app.models import AuditEvent, Credential, Tenant, User, WorkflowVersion
from app.services.credential_service import CredentialService
from app.services.execution_submission import ExecutionSubmissionService
from app.services.workflow_service import WorkflowService
from app.workflow_validation import WorkflowValidationError, validate_workflow_definition


def base_definition(steps: list[dict] | None = None) -> dict:
    return {
        "trigger": {"type": "webhook"},
        "steps": steps or [{"id": "normalize", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}}],
    }


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def seed_tenant(session, tenant_name: str = "Acme") -> tuple[Tenant, User]:
    tenant = Tenant(id=str(uuid4()), name=tenant_name, slug=f"{tenant_name.lower()}-{uuid4().hex[:8]}", status="ACTIVE")
    user = User(
        id=str(uuid4()),
        tenant_id=tenant.id,
        email=f"owner-{uuid4().hex[:8]}@example.com",
        display_name="Workflow Owner",
        role="OWNER",
        status="ACTIVE",
    )
    session.add_all([tenant, user])
    session.commit()
    return tenant, user


def create_workflow(service: WorkflowService, tenant: Tenant, user: User):
    return service.create_workflow(
        tenant_id=tenant.id,
        name="Customer Lead Enrichment",
        description="Enrich and route customer leads",
        created_by=user.id,
        definition=base_definition(),
    )


def test_workflow_publishes_versions_and_archives_previous_snapshot(db_session) -> None:
    tenant, user = seed_tenant(db_session)
    service = WorkflowService(db_session)
    workflow = create_workflow(service, tenant, user)
    version_one_id = workflow.current_version_id

    published_one = service.publish_workflow(tenant.id, workflow.id)
    version_one = db_session.query(WorkflowVersion).filter_by(id=version_one_id).one()
    assert published_one.status == "PUBLISHED"
    assert published_one.published_version_id == version_one.id
    assert version_one.status == "PUBLISHED"
    assert version_one.published_at is not None

    draft_two = service.create_draft_from_published(tenant.id, workflow.id, created_by=user.id)
    assert draft_two.version == 2
    assert draft_two.status == "DRAFT"
    assert draft_two.definition == version_one.definition
    assert service.create_draft_from_published(tenant.id, workflow.id, created_by=user.id).id == draft_two.id

    changed_definition = base_definition([
        {"id": "normalize", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}},
        {"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "priority", "labels": ["HIGH", "NORMAL"]}},
    ])
    saved_draft = service.update_draft(
        tenant_id=tenant.id,
        workflow_id=workflow.id,
        name="Customer Lead Enrichment v2",
        description="Second draft description",
        definition=changed_definition,
        updated_by=user.id,
    )
    assert saved_draft.id == draft_two.id
    assert saved_draft.name == "Customer Lead Enrichment v2"
    assert version_one.name == "Customer Lead Enrichment"
    assert version_one.definition == base_definition()
    assert version_one.status == "PUBLISHED"

    published_two = service.publish_workflow(tenant.id, workflow.id)
    db_session.refresh(version_one)
    assert published_two.status == "PUBLISHED"
    assert published_two.published_version_id == draft_two.id
    assert version_one.status == "ARCHIVED"
    assert version_one.archived_at is not None
    assert service.publish_workflow(tenant.id, workflow.id).published_version_id == draft_two.id
    assert [item.version for item in service.list_versions(tenant.id, workflow.id)] == [2, 1]
    audit_types = {event.event_type for event in db_session.query(AuditEvent).filter_by(entity_id=workflow.id).all()}
    assert {"workflow_created", "workflow_published", "workflow_draft_created", "workflow_draft_updated", "workflow_version_archived"}.issubset(audit_types)
    assert all("definition" not in event.event_metadata for event in db_session.query(AuditEvent).filter_by(entity_id=workflow.id).all())


def test_edits_to_published_workflow_do_not_change_execution_version(db_session) -> None:
    tenant, user = seed_tenant(db_session)
    service = WorkflowService(db_session)
    workflow = create_workflow(service, tenant, user)
    published = service.publish_workflow(tenant.id, workflow.id)
    original_definition = db_session.query(WorkflowVersion).filter_by(id=published.published_version_id).one().definition

    service.update_draft(
        tenant_id=tenant.id,
        workflow_id=workflow.id,
        name="Draft only",
        description=None,
        definition=base_definition([{"id": "new_step", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}}]),
        updated_by=user.id,
    )
    submitted = ExecutionSubmissionService(db_session).submit(
        tenant_id=tenant.id,
        workflow_id=workflow.id,
        trigger_type="webhook",
        payload={"email": "person@example.com"},
    )
    pinned_version = db_session.query(WorkflowVersion).filter_by(id=submitted.execution.workflow_version_id).one()

    assert pinned_version.id == published.published_version_id
    assert pinned_version.definition == original_definition
    assert submitted.workflow_version == 1
    assert workflow.current_version_id != workflow.published_version_id


def test_execution_rejects_explicit_draft_version_of_published_workflow(db_session) -> None:
    tenant, user = seed_tenant(db_session)
    service = WorkflowService(db_session)
    workflow = create_workflow(service, tenant, user)
    service.publish_workflow(tenant.id, workflow.id)
    draft = service.create_draft_from_published(tenant.id, workflow.id, created_by=user.id)

    with pytest.raises(ValueError, match="WORKFLOW_VERSION_NOT_PUBLISHED"):
        ExecutionSubmissionService(db_session).submit(
            tenant_id=tenant.id,
            workflow_id=workflow.id,
            workflow_version_id=draft.id,
            trigger_type="manual",
            payload={},
        )


def test_publish_validation_rejects_unknown_action_invalid_version_and_variables(db_session) -> None:
    tenant, user = seed_tenant(db_session)
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        tenant_id=tenant.id,
        name="Invalid draft",
        description=None,
        created_by=user.id,
        definition=base_definition([
            {"id": "first", "type": "action", "action_type": "NOT_REGISTERED", "action_version": "8", "config": {}},
            {"id": "second", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/{{steps.later.body.id}}"}},
        ]),
    )

    result = service.validate_current_version(tenant.id, workflow.id)
    codes = {error["code"] for error in result["errors"]}
    assert not result["valid"]
    assert {"ACTION_TYPE_UNKNOWN", "VARIABLE_REFERENCE_INVALID"}.issubset(codes)
    with pytest.raises(Exception) as exc_info:
        service.publish_workflow(tenant.id, workflow.id)
    assert getattr(exc_info.value, "errors", None)
    assert workflow.status == "DRAFT"


def test_workflow_validation_rejects_event_trigger_without_an_intake_path() -> None:
    definition = {
        "trigger": {"type": "event", "provider": "SLACK"},
        "steps": [{"id": "normalize", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}}],
    }

    with pytest.raises(WorkflowValidationError, match="Unsupported workflow trigger type"):
        validate_workflow_definition(definition)


def test_publish_rejects_legacy_generic_step_from_existing_draft(db_session) -> None:
    tenant, user = seed_tenant(db_session)
    service = WorkflowService(db_session)
    workflow = create_workflow(service, tenant, user)
    version = db_session.query(WorkflowVersion).filter_by(id=workflow.current_version_id).one()
    version.definition = base_definition([{"id": "legacy", "type": "transform", "config": {"field": "email"}}])
    db_session.commit()

    validation = service.validate_current_version(tenant.id, workflow.id)
    assert validation["valid"] is False
    assert validation["errors"][0]["code"] == "STEP_TYPE_UNSUPPORTED"
    with pytest.raises(WorkflowValidationError) as exc_info:
        service.publish_workflow(tenant.id, workflow.id)

    assert exc_info.value.errors[0]["code"] == "STEP_TYPE_UNSUPPORTED"
    assert workflow.status == "DRAFT"


def test_publish_validation_requires_valid_tenant_credential_and_action_version(db_session) -> None:
    tenant, user = seed_tenant(db_session, "Owner")
    other_tenant, _other_user = seed_tenant(db_session, "Other")
    credential_service = CredentialService(db_session, [Fernet.generate_key().decode()])
    credential = credential_service.create(
        tenant_id=other_tenant.id,
        name="Other tenant CRM",
        provider="HTTP",
        secret_material={"Authorization": "Bearer not-exposed"},
    )
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        tenant_id=tenant.id,
        name="Cross tenant credential",
        description=None,
        created_by=user.id,
        definition=base_definition([
            {
                "id": "call_crm",
                "type": "HTTP_REQUEST",
                "action_version": "999",
                "config": {"url": "https://api.example.com/leads", "credential_id": credential.id},
            }
        ]),
    )

    result = service.validate_current_version(tenant.id, workflow.id)
    codes = {error["code"] for error in result["errors"]}
    assert {"ACTION_VERSION_UNSUPPORTED", "CREDENTIAL_UNAVAILABLE"}.issubset(codes)
    assert "not-exposed" not in str(result)

    credential_service.revoke(tenant_id=other_tenant.id, credential_id=credential.id)
    credential_query = db_session.query(Credential).filter_by(id=credential.id).one()
    assert credential_query.status == "REVOKED"


def test_valid_http_draft_publishes_only_with_active_tenant_credential(db_session, monkeypatch) -> None:
    tenant, user = seed_tenant(db_session)
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "credential_encryption_keys", [key])
    credential_service = CredentialService(db_session, [key])
    credential = credential_service.create(
        tenant_id=tenant.id,
        name="CRM",
        provider="HTTP",
        secret_material={"Authorization": "Bearer private"},
    )
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        tenant_id=tenant.id,
        name="Valid HTTP workflow",
        description=None,
        created_by=user.id,
        definition=base_definition([
            {"id": "lookup", "type": "HTTP_REQUEST", "action_version": "1", "config": {"url": "https://api.example.com/leads", "credential_id": credential.id}},
            {"id": "followup", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads/{{steps.lookup.body.id}}"}},
        ]),
    )

    assert service.validate_current_version(tenant.id, workflow.id)["valid"]
    published = service.publish_workflow(tenant.id, workflow.id)
    assert published.status == "PUBLISHED"
    assert published.published_version_id == workflow.current_version_id


def test_archive_blocks_future_edits_and_publishing(db_session) -> None:
    tenant, user = seed_tenant(db_session)
    service = WorkflowService(db_session)
    workflow = create_workflow(service, tenant, user)
    service.publish_workflow(tenant.id, workflow.id)
    archived = service.archive_workflow(tenant.id, workflow.id)

    assert archived.status == "ARCHIVED"
    with pytest.raises(Exception):
        service.create_draft_from_published(tenant.id, workflow.id, created_by=user.id)
