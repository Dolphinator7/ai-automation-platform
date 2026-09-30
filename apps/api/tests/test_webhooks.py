from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.models import Tenant, User, Workflow, WorkflowExecution, WorkflowVersion
from app.services.workflow_execution import WorkflowExecutionService


class MockRequest:
    def __init__(self, payload: bytes | str, headers: dict[str, str] | None = None):
        self._payload = payload.encode() if isinstance(payload, str) else payload
        self.headers = headers or {}

    async def body(self) -> bytes:
        return self._payload


@pytest.fixture
def db_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def seed_active_workflow(session, tenant_id: str, workflow_name: str = "Lead intake") -> Workflow:
    tenant = Tenant(id=tenant_id, name="Acme", slug=f"acme-{tenant_id[:8]}", status="ACTIVE")
    user = User(
        id=str(uuid4()),
        tenant_id=tenant_id,
        email=f"ops-{tenant_id[:8]}@acme.com",
        display_name="Ops User",
        role="OWNER",
        status="ACTIVE",
    )
    workflow = Workflow(
        id=str(uuid4()),
        tenant_id=tenant_id,
        name=workflow_name,
        description="Webhook trigger workflow",
        status="ACTIVE",
        created_by=user.id,
    )
    version = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow.id,
        version=1,
        definition={
            "trigger": {"type": "webhook"},
            "steps": [{"id": "validate", "type": "transform", "config": {"field": "score"}}],
        },
        created_by=user.id,
    )
    session.add_all([tenant, user, workflow, version])
    session.commit()
    workflow.current_version_id = version.id
    session.commit()
    return workflow


def test_webhook_requires_existing_workflow(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    request = MockRequest(json.dumps({"hello": "world"}), headers={"X-Tenant-ID": "tenant-1"})

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(trigger_workflow_webhook("nonexistent", request=request, db=db_session, tenant_id="tenant-1"))

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail["code"] == "WORKFLOW_NOT_FOUND"


def test_webhook_rejects_unpublished_workflow(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    tenant = Tenant(id=tenant_id, name="Acme", slug=f"acme-{tenant_id[:8]}", status="ACTIVE")
    user = User(
        id=str(uuid4()),
        tenant_id=tenant_id,
        email=f"ops-{tenant_id[:8]}@acme.com",
        display_name="Ops User",
        role="OWNER",
        status="ACTIVE",
    )
    workflow = Workflow(
        id=str(uuid4()),
        tenant_id=tenant_id,
        name="Draft workflow",
        description="Not published",
        status="DRAFT",
        created_by=user.id,
    )
    version = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow.id,
        version=1,
        definition={"trigger": {"type": "webhook"}, "steps": []},
        created_by=user.id,
    )
    db_session.add_all([tenant, user, workflow, version])
    db_session.commit()
    workflow.current_version_id = version.id
    db_session.commit()

    request = MockRequest(json.dumps({"hello": "world"}), headers={"X-Tenant-ID": tenant_id})
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(trigger_workflow_webhook(workflow.id, request=request, db=db_session, tenant_id=tenant_id))

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "WORKFLOW_NOT_PUBLISHED"


def test_webhook_accepts_valid_published_workflow(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    workflow = seed_active_workflow(db_session, tenant_id)
    request = MockRequest(
        json.dumps({"lead_id": "abc123", "score": 42}),
        headers={"X-Tenant-ID": tenant_id, "X-Correlation-ID": "corr-123"},
    )

    response = asyncio.run(trigger_workflow_webhook(workflow.id, request=request, db=db_session, tenant_id=tenant_id))

    assert response["workflow_id"] == workflow.id
    assert response["workflow_version"] == 1
    assert response["status"] == "COMPLETED"
    assert response["correlation_id"] == "corr-123"
    assert response["execution_id"]


def test_webhook_rejects_missing_json_payload(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    workflow = seed_active_workflow(db_session, tenant_id)
    request = MockRequest("not-json", headers={"X-Tenant-ID": tenant_id, "Content-Type": "application/json"})

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(trigger_workflow_webhook(workflow.id, request=request, db=db_session, tenant_id=tenant_id))

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "WEBHOOK_INVALID_JSON"


def test_webhook_reuses_existing_execution_for_same_idempotency_key(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    workflow = seed_active_workflow(db_session, tenant_id)

    request_1 = MockRequest(json.dumps({"lead_id": "abc123"}), headers={"X-Tenant-ID": tenant_id, "Idempotency-Key": "lead-123"})
    request_2 = MockRequest(json.dumps({"lead_id": "abc123"}), headers={"X-Tenant-ID": tenant_id, "Idempotency-Key": "lead-123"})

    response_1 = asyncio.run(trigger_workflow_webhook(workflow.id, request=request_1, db=db_session, tenant_id=tenant_id))
    response_2 = asyncio.run(trigger_workflow_webhook(workflow.id, request=request_2, db=db_session, tenant_id=tenant_id))

    assert response_1["execution_id"] == response_2["execution_id"]


def test_webhook_same_idempotency_key_on_different_workflow_is_allowed(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    tenant = Tenant(id=tenant_id, name="Acme", slug=f"acme-{tenant_id[:8]}", status="ACTIVE")
    user = User(
        id=str(uuid4()),
        tenant_id=tenant_id,
        email=f"ops-{tenant_id[:8]}@acme.com",
        display_name="Ops User",
        role="OWNER",
        status="ACTIVE",
    )
    workflow_one = Workflow(
        id=str(uuid4()),
        tenant_id=tenant_id,
        name="Workflow A",
        description="Webhook trigger workflow",
        status="ACTIVE",
        created_by=user.id,
    )
    workflow_two = Workflow(
        id=str(uuid4()),
        tenant_id=tenant_id,
        name="Workflow B",
        description="Webhook trigger workflow",
        status="ACTIVE",
        created_by=user.id,
    )
    version_one = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow_one.id,
        version=1,
        definition={"trigger": {"type": "webhook"}, "steps": []},
        created_by=user.id,
    )
    version_two = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow_two.id,
        version=1,
        definition={"trigger": {"type": "webhook"}, "steps": []},
        created_by=user.id,
    )
    db_session.add_all([tenant, user, workflow_one, workflow_two, version_one, version_two])
    db_session.commit()
    workflow_one.current_version_id = version_one.id
    workflow_two.current_version_id = version_two.id
    db_session.commit()

    request_1 = MockRequest(json.dumps({"value": 1}), headers={"X-Tenant-ID": tenant_id, "Idempotency-Key": "shared-key"})
    request_2 = MockRequest(json.dumps({"value": 2}), headers={"X-Tenant-ID": tenant_id, "Idempotency-Key": "shared-key"})

    response_1 = asyncio.run(trigger_workflow_webhook(workflow_one.id, request=request_1, db=db_session, tenant_id=tenant_id))
    response_2 = asyncio.run(trigger_workflow_webhook(workflow_two.id, request=request_2, db=db_session, tenant_id=tenant_id))

    assert response_1["execution_id"] != response_2["execution_id"]


def test_webhook_generates_correlation_id_when_missing(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    workflow = seed_active_workflow(db_session, tenant_id)
    request = MockRequest(json.dumps({"lead_id": "abc123"}), headers={"X-Tenant-ID": tenant_id})

    response = asyncio.run(trigger_workflow_webhook(workflow.id, request=request, db=db_session, tenant_id=tenant_id))

    assert response["correlation_id"]


def test_webhook_rejects_invalid_correlation_id(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    workflow = seed_active_workflow(db_session, tenant_id)
    request = MockRequest(json.dumps({"lead_id": "abc123"}), headers={"X-Tenant-ID": tenant_id, "X-Correlation-ID": "bad value with spaces"})

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(trigger_workflow_webhook(workflow.id, request=request, db=db_session, tenant_id=tenant_id))

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["code"] == "CORRELATION_ID_INVALID"


def test_execution_history_records_correlation_and_payload(db_session) -> None:
    from app.api.routes.webhooks import trigger_workflow_webhook

    tenant_id = str(uuid4())
    workflow = seed_active_workflow(db_session, tenant_id)
    request = MockRequest(json.dumps({"lead_id": "abc123"}), headers={"X-Tenant-ID": tenant_id, "X-Correlation-ID": "corr-42"})

    response = asyncio.run(trigger_workflow_webhook(workflow.id, request=request, db=db_session, tenant_id=tenant_id))
    execution = db_session.query(WorkflowExecution).filter_by(id=response["execution_id"]).one()

    assert execution.correlation_id == "corr-42"
    assert execution.payload == {"lead_id": "abc123"}
    assert execution.workflow_version_id == workflow.current_version_id


def test_execution_service_duplicate_idempotency_key_still_raises_for_service(db_session) -> None:
    tenant_id = str(uuid4())
    workflow = seed_active_workflow(db_session, tenant_id)

    service = WorkflowExecutionService(db_session)
    service.enqueue_execution(tenant_id, workflow.id, trigger_type="manual", idempotency_key="dup-1")

    with pytest.raises(ValueError, match="IDEMPOTENCY_CONFLICT"):
        service.enqueue_execution(tenant_id, workflow.id, trigger_type="manual", idempotency_key="dup-1")
