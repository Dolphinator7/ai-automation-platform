from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models import Tenant, User, Workflow, WorkflowExecution, WorkflowStepExecution, WorkflowVersion
from app.services.workflow_execution import WorkflowExecutionService
from app.services.workflow_service import WorkflowService
from app.workflow_validation import WorkflowValidationError, validate_workflow_definition


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def test_validate_workflow_definition_accepts_valid_definition() -> None:
    payload = {
        "trigger": {"type": "manual"},
        "steps": [
            {"id": "lookup", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}},
            {"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "lead", "labels": ["QUALIFIED", "UNQUALIFIED"]}},
        ],
    }

    validated = validate_workflow_definition(payload)

    assert validated["trigger"]["type"] == "manual"
    assert [step["id"] for step in validated["steps"]] == ["lookup", "classify"]


@pytest.mark.parametrize("step_type", ["transform", "condition", "notification", "webhook", "ai", "approval"])
def test_validate_workflow_definition_rejects_unimplemented_legacy_steps(step_type: str) -> None:
    payload = {
        "trigger": {"type": "manual"},
        "steps": [{"id": "legacy", "type": step_type, "config": {}}],
    }

    with pytest.raises(WorkflowValidationError) as exc_info:
        validate_workflow_definition(payload)

    assert exc_info.value.errors == [{
        "code": "STEP_TYPE_UNSUPPORTED",
        "path": "steps[0].type",
        "message": f"Step type '{step_type}' is not implemented. Use a registered workflow action.",
    }]


def test_validate_workflow_definition_rejects_invalid_step_type() -> None:
    payload = {
        "trigger": {"type": "manual"},
        "steps": [{"id": "bad_step", "type": "unknown_action", "config": {}}],
    }

    with pytest.raises(WorkflowValidationError):
        validate_workflow_definition(payload)


def test_workflow_service_creates_version_and_preserves_history(db_session) -> None:
    tenant = Tenant(id=str(uuid4()), name="Acme", slug="acme", status="ACTIVE")
    user = User(id=str(uuid4()), tenant_id=tenant.id, email="ops@acme.com", display_name="Ops User", role="OWNER", status="ACTIVE")
    db_session.add_all([tenant, user])
    db_session.commit()

    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        tenant_id=tenant.id,
        name="Lead qualification",
        description="Lead qualification pipeline",
        created_by=user.id,
        definition={
            "trigger": {"type": "manual"},
            "steps": [{"id": "validate", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/score"}}],
        },
    )

    assert workflow.current_version_id is not None
    version_1 = db_session.query(WorkflowVersion).filter_by(workflow_id=workflow.id).one()
    assert version_1.version == 1

    workflow_v2 = service.create_version(
        workflow_id=workflow.id,
        tenant_id=tenant.id,
        created_by=user.id,
        definition={
            "trigger": {"type": "manual"},
            "steps": [
                {"id": "validate", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/score"}},
                {"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "score", "labels": ["HIGH", "LOW"]}},
            ],
        },
    )

    versions = db_session.query(WorkflowVersion).filter_by(workflow_id=workflow.id).all()
    assert len(versions) == 2
    current_workflow = db_session.query(Workflow).filter_by(id=workflow.id).one()
    assert current_workflow.current_version_id == workflow_v2.id
    assert workflow_v2.version == max(v.version for v in versions)


def test_execution_service_fails_legacy_noop_steps_before_execution(db_session) -> None:
    tenant = Tenant(id=str(uuid4()), name="Acme", slug="acme", status="ACTIVE")
    user = User(id=str(uuid4()), tenant_id=tenant.id, email="ops@acme.com", display_name="Ops User", role="OWNER", status="ACTIVE")
    workflow = Workflow(
        id=str(uuid4()),
        tenant_id=tenant.id,
        name="Support triage",
        description="route requests",
        status="ACTIVE",
        created_by=user.id,
    )
    workflow_version = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow.id,
        version=1,
        definition={
            "trigger": {"type": "webhook"},
            "steps": [
                {"id": "classify", "type": "ai", "config": {"prompt": "classify request"}},
                {"id": "notify", "type": "notification", "config": {"channel": "slack"}},
            ],
        },
        created_by=user.id,
    )
    db_session.add_all([tenant, user, workflow, workflow_version])
    db_session.commit()
    workflow.current_version_id = workflow_version.id
    db_session.commit()

    service = WorkflowExecutionService(db_session)
    execution = service.enqueue_execution(
        tenant_id=tenant.id,
        workflow_id=workflow.id,
        trigger_type="manual",
        idempotency_key="support-triage-1",
        created_by=user.id,
    )

    assert execution.status == "QUEUED"
    final_execution = service.execute_execution(execution.id, tenant_id=tenant.id)
    assert final_execution.status == "FAILED"
    assert final_execution.error_code == "STEP_TYPE_UNSUPPORTED"
    assert "not implemented" in final_execution.error_message
    assert db_session.query(WorkflowExecution).filter_by(id=execution.id).one().status == "FAILED"
    assert db_session.query(WorkflowStepExecution).filter_by(execution_id=execution.id).count() == 0


def test_execution_service_rejects_duplicate_idempotency_key(db_session) -> None:
    tenant = Tenant(id=str(uuid4()), name="Acme", slug="acme", status="ACTIVE")
    user = User(id=str(uuid4()), tenant_id=tenant.id, email="ops@acme.com", display_name="Ops User", role="OWNER", status="ACTIVE")
    workflow = Workflow(
        id=str(uuid4()),
        tenant_id=tenant.id,
        name="Invoice processing",
        description="Process invoice",
        status="ACTIVE",
        created_by=user.id,
    )
    version = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow.id,
        version=1,
        definition={
            "trigger": {"type": "manual"},
            "steps": [{"id": "validate", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/amount"}}],
        },
        created_by=user.id,
    )
    db_session.add_all([tenant, user, workflow, version])
    db_session.commit()
    workflow.current_version_id = version.id
    db_session.commit()

    service = WorkflowExecutionService(db_session)
    service.enqueue_execution(tenant.id, workflow.id, trigger_type="manual", idempotency_key="dup-1", created_by=user.id)

    with pytest.raises(ValueError):
        service.enqueue_execution(tenant.id, workflow.id, trigger_type="manual", idempotency_key="dup-1", created_by=user.id)


def test_tenant_scoping_rejects_cross_tenant_access(db_session) -> None:
    tenant_a = Tenant(id=str(uuid4()), name="A", slug="tenant-a", status="ACTIVE")
    tenant_b = Tenant(id=str(uuid4()), name="B", slug="tenant-b", status="ACTIVE")
    user_a = User(id=str(uuid4()), tenant_id=tenant_a.id, email="a@tenant.com", display_name="A", role="OWNER", status="ACTIVE")
    workflow = Workflow(id=str(uuid4()), tenant_id=tenant_b.id, name="Cross tenant", description="secret", status="ACTIVE", created_by=user_a.id)
    version = WorkflowVersion(id=str(uuid4()), workflow_id=workflow.id, version=1, definition={"trigger": {"type": "manual"}, "steps": []}, created_by=user_a.id)
    db_session.add_all([tenant_a, tenant_b, user_a, workflow, version])
    db_session.commit()
    workflow.current_version_id = version.id
    db_session.commit()

    service = WorkflowService(db_session)
    with pytest.raises(PermissionError):
        service.get_workflow_for_tenant(tenant_a.id, workflow.id)
