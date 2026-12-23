from __future__ import annotations

from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models import Tenant, User, WorkflowVersion


def definition(steps: list[dict] | None = None) -> dict:
    return {
        "trigger": {"type": "webhook"},
        "steps": steps or [{"id": "normalize", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}}],
    }


@pytest.fixture
def api_session(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'workflow-api.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    original_keys = settings.credential_encryption_keys
    monkeypatch.setattr(settings, "credential_encryption_keys", [Fernet.generate_key().decode()])
    tenant_id = str(uuid4())
    tenant = Tenant(id=tenant_id, name="Workflow tenant", slug=f"workflow-{uuid4().hex[:8]}", status="ACTIVE")
    demo_user = User(
        id="demo-user",
        tenant_id=tenant_id,
        email=f"demo-{uuid4().hex[:8]}@example.com",
        display_name="Demo owner",
        role="OWNER",
        status="ACTIVE",
    )
    other_tenant_id = str(uuid4())
    other_tenant = Tenant(id=other_tenant_id, name="Other tenant", slug=f"other-{uuid4().hex[:8]}", status="ACTIVE")
    session.add_all([tenant, demo_user, other_tenant])
    session.commit()

    def override_get_db():
        try:
            yield session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield session, tenant_id, other_tenant_id
    finally:
        app.dependency_overrides.clear()
        monkeypatch.setattr(settings, "credential_encryption_keys", original_keys)
        session.close()
        engine.dispose()


def test_api_publishes_immutable_version_and_edits_new_draft(api_session) -> None:
    session, tenant_id, _other_tenant = api_session
    client = TestClient(app)
    headers = {"X-Tenant-ID": tenant_id}
    created = client.post(
        "/api/v1/workflows",
        headers=headers,
        json={"name": "Lead routing", "description": "Initial", "definition": definition()},
    )
    assert created.status_code == 201
    workflow_id = created.json()["id"]
    version_one = created.json()["current_version_id"]
    assert created.json()["status"] == "DRAFT"

    first_publish = client.post(f"/api/v1/workflows/{workflow_id}/publish", headers=headers)
    assert first_publish.status_code == 200
    assert first_publish.json()["status"] == "PUBLISHED"
    assert first_publish.json()["published_version_id"] == version_one
    assert client.post(f"/api/v1/workflows/{workflow_id}/publish", headers=headers).json()["published_version_id"] == version_one

    credential = client.post(
        "/api/v1/credentials",
        headers=headers,
        json={"name": "CRM integration", "provider": "HTTP", "secret": {"Authorization": "Bearer never-return"}},
    )
    assert credential.status_code == 201
    new_definition = definition([
        {
            "id": "crm_lookup",
            "type": "HTTP_REQUEST",
            "action_version": "1",
            "config": {
                "method": "GET",
                "url": "https://crm.example.com/leads?email={{trigger.email}}",
                "credential_id": credential.json()["id"],
            },
        }
    ])
    saved_draft = client.put(
        f"/api/v1/workflows/{workflow_id}/draft",
        headers=headers,
        json={"name": "Lead routing v2", "description": "Draft update", "definition": new_definition},
    )
    assert saved_draft.status_code == 200
    version_two = saved_draft.json()["id"]
    assert saved_draft.json()["status"] == "DRAFT"

    validated = client.post(f"/api/v1/workflows/{workflow_id}/validate", headers=headers)
    assert validated.status_code == 200
    assert validated.json()["valid"] is True
    second_publish = client.post(f"/api/v1/workflows/{workflow_id}/publish", headers=headers)
    assert second_publish.status_code == 200
    assert second_publish.json()["published_version_id"] == version_two

    old = client.get(f"/api/v1/workflows/{workflow_id}/versions/{version_one}", headers=headers)
    versions = client.get(f"/api/v1/workflows/{workflow_id}/versions", headers=headers)
    assert old.status_code == 200
    assert old.json()["status"] == "ARCHIVED"
    assert old.json()["name"] == "Lead routing"
    assert old.json()["definition"] == definition()
    assert versions.json()["total"] == 2
    assert session.query(WorkflowVersion).filter_by(id=version_one).one().definition == definition()
    assert "never-return" not in credential.text + saved_draft.text + second_publish.text


def test_api_validation_blocks_unknown_action_and_cross_tenant_credential(api_session) -> None:
    _session, tenant_id, other_tenant_id = api_session
    client = TestClient(app)
    owner_headers = {"X-Tenant-ID": tenant_id}
    other_headers = {"X-Tenant-ID": other_tenant_id}
    private_credential = client.post(
        "/api/v1/credentials",
        headers=other_headers,
        json={"name": "Private CRM", "provider": "HTTP", "secret": {"Authorization": "Bearer tenant-b-secret"}},
    )
    created = client.post(
        "/api/v1/workflows",
        headers=owner_headers,
        json={"name": "Invalid draft", "description": None, "definition": definition()},
    )
    workflow_id = created.json()["id"]
    draft = client.put(
        f"/api/v1/workflows/{workflow_id}/draft",
        headers=owner_headers,
        json={
            "name": "Invalid draft",
            "description": None,
            "definition": definition([
                {"id": "unknown", "type": "action", "action_type": "DOES_NOT_EXIST", "config": {}},
                {"id": "http", "type": "HTTP_REQUEST", "config": {"url": "https://crm.example.com", "credential_id": private_credential.json()["id"]}},
            ]),
        },
    )
    assert draft.status_code == 200
    result = client.post(f"/api/v1/workflows/{workflow_id}/validate", headers=owner_headers)
    codes = {item["code"] for item in result.json()["errors"]}
    assert {"ACTION_TYPE_UNKNOWN", "CREDENTIAL_UNAVAILABLE"}.issubset(codes)
    publish = client.post(f"/api/v1/workflows/{workflow_id}/publish", headers=owner_headers)
    assert publish.status_code == 422
    assert {item["code"] for item in publish.json()["error"]["details"]["errors"]} == codes
    cross_tenant = client.get(f"/api/v1/workflows/{workflow_id}", headers=other_headers)
    missing = client.get(f"/api/v1/workflows/{uuid4()}", headers=other_headers)
    assert cross_tenant.status_code == 404
    assert missing.status_code == 404
    assert cross_tenant.json()["error"]["code"] == missing.json()["error"]["code"]


def test_draft_persistence_rejects_inline_secrets_and_archive_blocks_editing(api_session) -> None:
    _session, tenant_id, _other = api_session
    client = TestClient(app)
    headers = {"X-Tenant-ID": tenant_id}
    created = client.post(
        "/api/v1/workflows",
        headers=headers,
        json={"name": "Safe draft", "definition": definition()},
    )
    workflow_id = created.json()["id"]
    invalid = client.put(
        f"/api/v1/workflows/{workflow_id}/draft",
        headers=headers,
        json={
            "name": "Safe draft",
            "description": None,
            "definition": definition([
                {"id": "call", "type": "HTTP_REQUEST", "config": {"url": "https://crm.example.com", "headers": {"Authorization": "Bearer must-not-persist"}}}
            ]),
        },
    )
    assert invalid.status_code == 400
    assert "must-not-persist" not in invalid.text

    nested_secret = client.put(
        f"/api/v1/workflows/{workflow_id}/draft",
        headers=headers,
        json={
            "name": "Safe draft",
            "description": None,
            "definition": definition([
                {"id": "call", "type": "HTTP_REQUEST", "config": {"url": "https://crm.example.com", "json_body": {"nested": [{"api_token": "nested-secret-value"}]}}}
            ]),
        },
    )
    assert nested_secret.status_code == 400
    assert "nested-secret-value" not in nested_secret.text

    assert client.post(f"/api/v1/workflows/{workflow_id}/publish", headers=headers).status_code == 200
    archived = client.post(f"/api/v1/workflows/{workflow_id}/archive", headers=headers)
    assert archived.status_code == 200
    assert archived.json()["status"] == "ARCHIVED"
    edit = client.put(
        f"/api/v1/workflows/{workflow_id}/draft",
        headers=headers,
        json={"name": "Cannot edit", "description": None, "definition": definition()},
    )
    assert edit.status_code == 409


def test_request_validation_errors_do_not_echo_raw_workflow_values(api_session) -> None:
    _session, tenant_id, _other = api_session
    response = TestClient(app).post(
        "/api/v1/workflows",
        headers={"X-Tenant-ID": tenant_id},
        json={
            "name": "Malformed",
            "definition": {"trigger": "Bearer secret-that-must-not-echo", "steps": []},
        },
    )
    assert response.status_code == 422
    assert "secret-that-must-not-echo" not in response.text
    assert "Bearer" not in response.text


def test_manual_trigger_queues_only_published_manual_workflows_with_idempotency(api_session) -> None:
    session, tenant_id, other_tenant_id = api_session
    client = TestClient(app)
    headers = {"X-Tenant-ID": tenant_id, "Idempotency-Key": "manual-demo-1"}
    created = client.post(
        "/api/v1/workflows",
        headers={"X-Tenant-ID": tenant_id},
        json={"name": "Manual report", "definition": {"trigger": {"type": "manual"}, "steps": [{"id": "format", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/report"}}]}},
    )
    workflow_id = created.json()["id"]
    draft_trigger = client.post(f"/api/v1/workflows/{workflow_id}/trigger", headers=headers, json={"payload": {"report": "daily"}})
    assert draft_trigger.status_code == 409
    assert client.post(f"/api/v1/workflows/{workflow_id}/publish", headers={"X-Tenant-ID": tenant_id}).status_code == 200

    first = client.post(f"/api/v1/workflows/{workflow_id}/trigger", headers=headers, json={"payload": {"report": "daily"}})
    second = client.post(f"/api/v1/workflows/{workflow_id}/trigger", headers=headers, json={"payload": {"report": "daily"}})
    assert first.status_code == second.status_code == 202
    assert first.json()["execution_id"] == second.json()["execution_id"]
    assert first.json()["status"] == "QUEUED"
    assert first.json()["trigger_type"] == "manual"
    foreign = client.post(f"/api/v1/workflows/{workflow_id}/trigger", headers={"X-Tenant-ID": other_tenant_id}, json={})
    assert foreign.status_code == 404
    from app.models import ExecutionJob
    assert session.query(ExecutionJob).filter_by(tenant_id=tenant_id).count() == 1
