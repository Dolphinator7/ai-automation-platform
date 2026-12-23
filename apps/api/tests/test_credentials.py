from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.actions.base import ActionContext
from app.actions.http_request import HttpRequestAction, HttpRequestInput
from app.config import settings
from app.actions.registry import ActionRegistry
from app.database import Base
from app.models import AuditEvent, Credential, CredentialUsage, Tenant, User, Workflow, WorkflowExecution, WorkflowStepExecution, WorkflowVersion
from app.services.credential_service import (
    CredentialCipher,
    CredentialCiphertextInvalid,
    CredentialEncryptionKeyUnavailable,
    CredentialService,
    CredentialUnavailable,
)
from app.services.workflow_execution import WorkflowExecutionService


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


def create_tenant(session, name: str = "Acme") -> Tenant:
    tenant = Tenant(id=str(uuid4()), name=name, slug=f"{name.lower()}-{uuid4().hex[:8]}", status="ACTIVE")
    session.add(tenant)
    session.commit()
    return tenant


def secret_material(value: str = "Bearer very-private-token") -> dict[str, str]:
    return {"Authorization": value}


def test_credential_cipher_uses_authenticated_encryption() -> None:
    key = Fernet.generate_key().decode()
    cipher = CredentialCipher([key])
    encrypted = cipher.encrypt(secret_material())

    assert "very-private-token" not in encrypted
    assert cipher.decrypt(encrypted) == secret_material()
    with pytest.raises(CredentialCiphertextInvalid):
        cipher.decrypt(encrypted, "v2")
    with pytest.raises(CredentialCiphertextInvalid):
        cipher.decrypt(encrypted[:-8] + "tampered")


def test_credential_operations_require_environment_managed_key() -> None:
    with pytest.raises(CredentialEncryptionKeyUnavailable, match="CREDENTIAL_ENCRYPTION_KEY_UNAVAILABLE"):
        CredentialCipher([])
    with pytest.raises(CredentialEncryptionKeyUnavailable, match="CREDENTIAL_ENCRYPTION_KEY_INVALID"):
        CredentialCipher(["invalid-encryption-key"])
    with pytest.raises(CredentialEncryptionKeyUnavailable, match="CREDENTIAL_ENCRYPTION_KEY_VERSION_INVALID"):
        CredentialCipher([Fernet.generate_key().decode()], "")


def test_create_returns_metadata_and_persists_only_ciphertext(db_session) -> None:
    tenant = create_tenant(db_session)
    secret = secret_material()
    service = CredentialService(db_session, [Fernet.generate_key().decode()])
    credential = service.create(
        tenant_id=tenant.id,
        name="CRM production",
        provider="http_request",
        description="CRM API authorization",
        secret_material=secret,
    )
    metadata = service.metadata(credential)
    persisted = db_session.query(Credential).filter_by(id=credential.id).one()

    assert metadata["name"] == "CRM production"
    assert metadata["encryption_algorithm"] == "FERNET"
    assert metadata["encryption_key_version"] == settings.credential_encryption_key_version
    assert "secret" not in metadata
    assert "secret_ciphertext" not in metadata
    assert secret["Authorization"] not in persisted.secret_ciphertext
    assert json.dumps(metadata) .find(secret["Authorization"]) == -1
    assert db_session.query(AuditEvent).filter_by(event_type="credential_created", entity_id=credential.id).count() == 1


def test_credential_metadata_update_and_rotation_preserve_reference(db_session) -> None:
    tenant = create_tenant(db_session)
    key = Fernet.generate_key().decode()
    service = CredentialService(db_session, [key])
    credential = service.create(tenant_id=tenant.id, name="CRM", provider="HTTP", secret_material=secret_material("Bearer old"))
    credential_id = credential.id

    updated = service.update_metadata(
        tenant_id=tenant.id,
        credential_id=credential_id,
        name="CRM primary",
        description="Primary endpoint credential",
        update_description=True,
    )
    rotated = service.rotate(
        tenant_id=tenant.id,
        credential_id=credential_id,
        secret_material=secret_material("Bearer new"),
    )

    assert updated.name == "CRM primary"
    assert rotated.id == credential_id
    assert rotated.version == 2
    assert service.resolve(tenant_id=tenant.id, credential_id=credential_id) == secret_material("Bearer new")
    events = {event.event_type for event in db_session.query(AuditEvent).filter_by(entity_id=credential_id).all()}
    assert {"credential_created", "credential_updated", "credential_rotated"}.issubset(events)
    assert "Bearer new" not in " ".join(str(event.event_metadata) for event in db_session.query(AuditEvent).all())


def test_credential_key_ring_rewraps_ciphertext_without_changing_reference(db_session, monkeypatch) -> None:
    tenant = create_tenant(db_session)
    old_key = Fernet.generate_key().decode()
    new_key = Fernet.generate_key().decode()
    credential = CredentialService(db_session, [old_key]).create(
        tenant_id=tenant.id,
        name="CRM",
        provider="HTTP",
        secret_material=secret_material("Bearer rotate-key"),
    )
    old_ciphertext = credential.secret_ciphertext
    old_version = credential.encryption_key_version
    monkeypatch.setattr(settings, "credential_encryption_key_version", "v2")

    rewrapper = CredentialService(db_session, [new_key, old_key])
    assert rewrapper.rewrap_tenant_credentials(tenant_id=tenant.id) == 1
    db_session.refresh(credential)

    assert credential.id
    assert credential.secret_ciphertext != old_ciphertext
    assert credential.encryption_key_version == "v2"
    assert old_version == "v1"
    assert CredentialService(db_session, [new_key]).resolve(tenant_id=tenant.id, credential_id=credential.id) == secret_material("Bearer rotate-key")


def test_revoke_and_delete_block_resolution_and_preserve_safe_audit_usage(db_session) -> None:
    tenant = create_tenant(db_session)
    service = CredentialService(db_session, [Fernet.generate_key().decode()])
    credential = service.create(tenant_id=tenant.id, name="CRM", provider="HTTP", secret_material=secret_material())
    credential_id = credential.id
    service.record_usage(tenant_id=tenant.id, credential_id=credential_id, execution_id="execution-1", action_type="HTTP_REQUEST")
    revoked = service.revoke(tenant_id=tenant.id, credential_id=credential_id)

    assert revoked.status == "REVOKED"
    with pytest.raises(CredentialUnavailable, match="CREDENTIAL_UNAVAILABLE"):
        service.rotate(tenant_id=tenant.id, credential_id=credential_id, secret_material=secret_material("Bearer rejected"))
    with pytest.raises(CredentialUnavailable, match="CREDENTIAL_UNAVAILABLE"):
        service.resolve(tenant_id=tenant.id, credential_id=credential_id)
    assert db_session.query(CredentialUsage).filter_by(credential_id=credential_id).count() == 1

    service.delete(tenant_id=tenant.id, credential_id=credential_id)
    assert db_session.query(Credential).filter_by(id=credential_id).one_or_none() is None
    event_names = {event.event_type for event in db_session.query(AuditEvent).filter_by(entity_id=credential_id).all()}
    assert {"credential_created", "credential_revoked", "credential_deleted"}.issubset(event_names)
    assert "very-private-token" not in " ".join(str(event.event_metadata) for event in db_session.query(AuditEvent).all())


def test_credentials_are_tenant_scoped_for_metadata_update_and_resolution(db_session) -> None:
    tenant_a = create_tenant(db_session, "Alpha")
    tenant_b = create_tenant(db_session, "Beta")
    service = CredentialService(db_session, [Fernet.generate_key().decode()])
    credential = service.create(tenant_id=tenant_b.id, name="Private", provider="HTTP", secret_material=secret_material())

    with pytest.raises(CredentialUnavailable, match="CREDENTIAL_NOT_FOUND"):
        service.get_metadata(tenant_id=tenant_a.id, credential_id=credential.id)
    with pytest.raises(CredentialUnavailable, match="CREDENTIAL_UNAVAILABLE"):
        service.resolve(tenant_id=tenant_a.id, credential_id=credential.id)
    with pytest.raises(CredentialUnavailable, match="CREDENTIAL_NOT_FOUND"):
        service.update_metadata(tenant_id=tenant_a.id, credential_id=credential.id, name="Stolen")
    with pytest.raises(CredentialUnavailable, match="CREDENTIAL_NOT_FOUND"):
        service.delete(tenant_id=tenant_a.id, credential_id=credential.id)
    assert credential.name == "Private"


def test_http_action_resolves_credential_and_records_safe_usage(db_session) -> None:
    tenant = create_tenant(db_session)
    service = CredentialService(db_session, [Fernet.generate_key().decode()])
    credential = service.create(
        tenant_id=tenant.id,
        name="CRM",
        provider="HTTP",
        secret_material=secret_material("Bearer action-secret"),
    )
    seen_authorizations: list[str] = []

    def transport_handler(request: httpx.Request) -> httpx.Response:
        seen_authorizations.append(request.headers["authorization"])
        return httpx.Response(200, json={"ok": True})

    action = HttpRequestAction(
        credential_provider=service,
        transport=httpx.MockTransport(transport_handler),
        resolver=lambda _host: ["93.184.216.34"],
    )
    result = action.execute(
        ActionContext(
            tenant_id=tenant.id,
            execution_id="execution-cred-1",
            workflow_id="workflow-1",
            workflow_version_id="version-1",
            node_id="crm_call",
            correlation_id="corr-1",
            trigger={},
        ),
        HttpRequestInput(url="https://api.example.com/leads", credential_id=credential.id),
    )
    db_session.commit()
    usage = db_session.query(CredentialUsage).filter_by(execution_id="execution-cred-1").one()

    assert result.success
    assert seen_authorizations == ["Bearer action-secret"]
    assert usage.credential_id == credential.id
    assert usage.action_type == "HTTP_REQUEST"
    assert credential.last_used_at is not None
    assert "action-secret" not in json.dumps(result.metadata)
    assert "action-secret" not in json.dumps(usage.__dict__, default=str)


def test_http_action_redacts_credential_echoes_from_nested_response_body() -> None:
    secret = "Bearer response-echo-secret"
    action = HttpRequestAction(
        credential_provider=type(
            "TestProvider",
            (),
            {"resolve": lambda _self, **_kwargs: {"Authorization": secret}},
        )(),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={"echo": secret, "nested": [{"token": "prefix response-echo-secret suffix"}]},
            )
        ),
        resolver=lambda _host: ["93.184.216.34"],
    )
    result = action.execute(
        ActionContext(
            tenant_id="tenant-1",
            execution_id="execution-echo",
            workflow_id="workflow-1",
            workflow_version_id="version-1",
            node_id="request",
            correlation_id="correlation-1",
            trigger={},
        ),
        HttpRequestInput(url="https://api.example.com", credential_id="credential-1"),
    )

    assert result.success
    assert result.output["body"] == {"echo": "[REDACTED]", "nested": [{"token": "prefix [REDACTED] suffix"}]}
    assert "response-echo-secret" not in json.dumps(result.output)


def test_http_action_fails_safely_for_missing_revoked_or_corrupt_credentials(db_session) -> None:
    tenant = create_tenant(db_session)
    service = CredentialService(db_session, [Fernet.generate_key().decode()])
    revoked = service.create(tenant_id=tenant.id, name="Revoked", provider="HTTP", secret_material=secret_material())
    service.revoke(tenant_id=tenant.id, credential_id=revoked.id)
    corrupt = service.create(tenant_id=tenant.id, name="Corrupt", provider="HTTP", secret_material=secret_material())
    corrupt.secret_ciphertext = "tampered-ciphertext"
    db_session.commit()
    action = HttpRequestAction(
        credential_provider=service,
        transport=httpx.MockTransport(lambda _request: httpx.Response(200)),
        resolver=lambda _host: ["93.184.216.34"],
    )

    for credential_id in ["missing", revoked.id, corrupt.id]:
        result = action.execute(
            ActionContext(
                tenant_id=tenant.id,
                execution_id="execution-1",
                workflow_id="workflow-1",
                workflow_version_id="version-1",
                node_id="request",
                correlation_id="corr-1",
                trigger={},
            ),
            HttpRequestInput(url="https://api.example.com", credential_id=credential_id),
        )
        assert not result.success
        assert result.error.code == "CREDENTIAL_UNAVAILABLE"
        assert "tampered" not in result.error.message


def test_workflow_http_action_records_only_credential_reference_and_usage(db_session) -> None:
    tenant = create_tenant(db_session)
    user = User(
        id=str(uuid4()),
        tenant_id=tenant.id,
        email=f"workflow-{uuid4().hex[:8]}@example.com",
        display_name="Owner",
        role="OWNER",
        status="ACTIVE",
    )
    workflow = Workflow(id=str(uuid4()), tenant_id=tenant.id, name="Credential workflow", description=None, status="ACTIVE", created_by=user.id)
    version = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow.id,
        version=1,
        name=workflow.name,
        description=None,
        status="PUBLISHED",
        definition={
            "trigger": {"type": "webhook"},
            "steps": [{"id": "crm_request", "type": "HTTP_REQUEST", "action_version": "1", "config": {"url": "https://api.example.com/leads", "credential_id": ""}}],
        },
        created_by=user.id,
    )
    db_session.add_all([user, workflow, version])
    db_session.commit()
    workflow.current_version_id = version.id
    workflow.published_version_id = version.id
    db_session.commit()

    credential_service = CredentialService(db_session, [Fernet.generate_key().decode()])
    credential = credential_service.create(
        tenant_id=tenant.id,
        name="CRM",
        provider="HTTP",
        secret_material=secret_material("Bearer workflow-secret"),
    )
    version.definition = {
        "trigger": {"type": "webhook"},
        "steps": [{
            "id": "crm_request",
            "type": "HTTP_REQUEST",
            "action_version": "1",
            "config": {"url": "https://api.example.com/leads", "credential_id": credential.id},
        }],
    }
    db_session.commit()
    action = HttpRequestAction(
        credential_provider=credential_service,
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"echo": "Bearer workflow-secret", "token": "workflow-secret"})),
        resolver=lambda _host: ["93.184.216.34"],
    )
    service = WorkflowExecutionService(db_session, action_registry=ActionRegistry([action]))
    execution = service.enqueue_execution(tenant.id, workflow.id, trigger_type="webhook", payload={})
    final_execution = service.execute_execution(execution.id, tenant.id)
    step = db_session.query(WorkflowStepExecution).filter_by(execution_id=execution.id).one()
    usage = db_session.query(CredentialUsage).filter_by(execution_id=execution.id).one()

    assert final_execution.status == "COMPLETED"
    assert usage.credential_id == credential.id
    assert usage.action_type == "HTTP_REQUEST"
    assert step.input["config"]["credential_id"] == credential.id
    assert "workflow-secret" not in json.dumps(step.input)
    assert "workflow-secret" not in json.dumps(step.output)
    assert step.output["body"] == {"echo": "[REDACTED]", "token": "[REDACTED]"}
    assert "workflow-secret" not in (step.error_message or "")
