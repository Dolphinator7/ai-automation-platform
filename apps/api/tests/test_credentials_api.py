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
from app.models import AuditEvent, Credential, Tenant


@pytest.fixture
def api_session(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'credential-api.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    original_keys = settings.credential_encryption_keys
    monkeypatch.setattr(settings, "credential_encryption_keys", [Fernet.generate_key().decode()])

    def override_get_db():
        try:
            yield session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    try:
        tenant_ids = [str(uuid4()), str(uuid4())]
        session.add_all(
            [
                Tenant(id=tenant_ids[0], name="Tenant A", slug=f"tenant-a-{uuid4().hex[:6]}", status="ACTIVE"),
                Tenant(id=tenant_ids[1], name="Tenant B", slug=f"tenant-b-{uuid4().hex[:6]}", status="ACTIVE"),
            ]
        )
        session.commit()
        yield session, tenant_ids
    finally:
        app.dependency_overrides.clear()
        monkeypatch.setattr(settings, "credential_encryption_keys", original_keys)
        session.close()
        engine.dispose()


def test_credential_api_returns_metadata_only_and_supports_rotation(api_session) -> None:
    session, (tenant_id, _other_tenant_id) = api_session
    client = TestClient(app)
    secret_value = "Bearer api-secret-never-return"
    headers = {"X-Tenant-ID": tenant_id}

    created = client.post(
        "/api/v1/credentials",
        headers=headers,
        json={"name": "CRM primary", "provider": "HTTP", "description": "CRM key", "secret": {"Authorization": secret_value}},
    )
    assert created.status_code == 201
    credential_id = created.json()["id"]
    assert "secret" not in created.text.lower()
    assert secret_value not in created.text

    retrieved = client.get(f"/api/v1/credentials/{credential_id}", headers=headers)
    listed = client.get("/api/v1/credentials", headers=headers)
    assert retrieved.status_code == 200
    assert retrieved.json()["name"] == "CRM primary"
    assert listed.json()["total"] == 1
    assert secret_value not in retrieved.text + listed.text
    credential = session.query(Credential).filter_by(id=credential_id).one()
    assert secret_value not in credential.secret_ciphertext

    updated = client.patch(
        f"/api/v1/credentials/{credential_id}",
        headers=headers,
        json={"name": "CRM primary", "description": "Updated metadata"},
    )
    assert updated.status_code == 200
    assert updated.json()["description"] == "Updated metadata"
    assert secret_value not in updated.text

    rotated = client.post(
        f"/api/v1/credentials/{credential_id}/rotate",
        headers=headers,
        json={"secret": {"Authorization": "Bearer rotated-secret"}},
    )
    assert rotated.status_code == 200
    assert rotated.json()["version"] == 2
    assert "rotated-secret" not in rotated.text

    revoked = client.post(f"/api/v1/credentials/{credential_id}/revoke", headers=headers)
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "REVOKED"

    deleted = client.delete(f"/api/v1/credentials/{credential_id}", headers=headers)
    assert deleted.status_code == 204
    events = {item.event_type for item in session.query(AuditEvent).filter_by(entity_id=credential_id).all()}
    assert {"credential_created", "credential_rotated", "credential_revoked", "credential_deleted"}.issubset(events)
    assert "api-secret-never-return" not in " ".join(str(item.event_metadata) for item in session.query(AuditEvent).all())


def test_credential_api_tenant_isolation_and_validation_errors_do_not_echo_secret(api_session) -> None:
    _session, (tenant_a, tenant_b) = api_session
    client = TestClient(app)
    create_response = client.post(
        "/api/v1/credentials",
        headers={"X-Tenant-ID": tenant_b},
        json={"name": "Private", "provider": "HTTP", "secret": {"Authorization": "Bearer private-secret"}},
    )
    credential_id = create_response.json()["id"]

    cross_tenant_read = client.get(f"/api/v1/credentials/{credential_id}", headers={"X-Tenant-ID": tenant_a})
    cross_tenant_patch = client.patch(
        f"/api/v1/credentials/{credential_id}",
        headers={"X-Tenant-ID": tenant_a},
        json={"name": "Stolen"},
    )
    cross_tenant_rotate = client.post(
        f"/api/v1/credentials/{credential_id}/rotate",
        headers={"X-Tenant-ID": tenant_a},
        json={"secret": {"Authorization": "Bearer attacker-secret"}},
    )
    cross_tenant_delete = client.delete(f"/api/v1/credentials/{credential_id}", headers={"X-Tenant-ID": tenant_a})

    assert [cross_tenant_read.status_code, cross_tenant_patch.status_code, cross_tenant_rotate.status_code, cross_tenant_delete.status_code] == [404, 404, 404, 404]

    invalid = client.post(
        "/api/v1/credentials",
        headers={"X-Tenant-ID": tenant_a},
        json={"name": "Invalid", "provider": "HTTP", "secret": {"Authorization": "Bearer sensitive-invalid"}, "unexpected": "field"},
    )
    assert invalid.status_code == 400
    assert "sensitive-invalid" not in invalid.text
    assert "Bearer" not in invalid.text


def test_credential_api_fails_closed_when_encryption_key_is_missing(api_session, monkeypatch) -> None:
    _session, (tenant_id, _other) = api_session
    monkeypatch.setattr(settings, "credential_encryption_keys", [])
    response = TestClient(app).post(
        "/api/v1/credentials",
        headers={"X-Tenant-ID": tenant_id},
        json={"name": "No key", "provider": "HTTP", "secret": {"Authorization": "Bearer value"}},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CREDENTIAL_ENCRYPTION_UNAVAILABLE"
    assert "Bearer value" not in response.text
