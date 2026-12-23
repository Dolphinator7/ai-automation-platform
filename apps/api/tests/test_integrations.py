from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.actions.defaults import create_default_action_registry
from app.actions.registry import ActionRegistry
from app.api.dependencies import get_tenant_id
from app.config import settings
from app.database import Base, get_db
from app.integrations.base import IntegrationCatalogEntry, IntegrationRegistry, UnknownIntegrationProvider
from app.integrations.defaults import create_default_integration_registry
from app.integrations.slack import IntegrationProviderError, SlackIntegration
from app.integrations.slack_action import SlackSendMessageAction, SlackSendMessageInput
from app.actions.base import ActionContext
from app.models import AuditEvent, Credential, ExecutionJob, IntegrationConnection, Tenant, User, WorkflowExecution, WorkflowStepExecution
from app.services.credential_service import CredentialService
from app.services.integration_service import IntegrationConnectionUnavailable, IntegrationService
from app.services.workflow_service import WorkflowService
from app.triggers.manual import ManualTriggerService
from app.worker import ExecutionWorker


@pytest.fixture
def integration_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'integrations.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = session_factory()
    monkeypatch.setattr(settings, "credential_encryption_keys", [Fernet.generate_key().decode()])
    try:
        yield db, session_factory
    finally:
        db.close()
        engine.dispose()


def seed_tenant(db, name: str):
    tenant_id = str(uuid4())
    tenant = Tenant(id=tenant_id, name=name, slug=f"{name.lower()}-{uuid4().hex[:8]}", status="ACTIVE")
    user = User(id=str(uuid4()), tenant_id=tenant_id, email=f"{uuid4().hex}@example.com", display_name="Ops owner", role="OWNER", status="ACTIVE")
    db.add_all([tenant, user])
    db.commit()
    return tenant, user


def create_credential(db, tenant_id: str, secret: str = "Bearer slack-secret") -> Credential:
    return CredentialService(db).create(
        tenant_id=tenant_id,
        name=f"Slack bot {uuid4().hex[:6]}",
        provider="SLACK",
        secret_material={"Authorization": secret},
    )


def test_integration_registry_catalog_unknown_provider_and_capabilities() -> None:
    registry = create_default_integration_registry()
    providers = {item.provider: item for item in registry.catalog()}
    assert providers["SLACK"].available
    assert "actions:send_message" in providers["SLACK"].capabilities
    assert "triggers:events" not in providers["SLACK"].capabilities
    assert not providers["GOOGLE_SHEETS"].available
    with pytest.raises(UnknownIntegrationProvider):
        registry.get("UNKNOWN")

    class TestProvider:
        catalog = IntegrationCatalogEntry("TEST", "Test", "Test provider", ("test",), True, "1")
        def test_connection(self, credentials, configuration): pass
        def normalize_event(self, event): return event

    registry.register(TestProvider())
    assert registry.get("test").catalog.provider == "TEST"


def test_connections_are_tenant_and_credential_scoped_and_audited(integration_db) -> None:
    db, _factory = integration_db
    tenant_a, _ = seed_tenant(db, "A")
    tenant_b, _ = seed_tenant(db, "B")
    credential_a = create_credential(db, tenant_a.id)
    credential_b = create_credential(db, tenant_b.id)
    service = IntegrationService(db)
    with pytest.raises(IntegrationConnectionUnavailable):
        service.create(tenant_id=tenant_a.id, provider="SLACK", name="Foreign credential", credential_id=credential_b.id)
    connection = service.create(tenant_id=tenant_a.id, provider="SLACK", name="Sales team", credential_id=credential_a.id, correlation_id="corr-1")
    assert connection.credential_id == credential_a.id
    assert service.metadata(connection)["health"]["status"] == "UNKNOWN"
    with pytest.raises(IntegrationConnectionUnavailable):
        service.get(tenant_id=tenant_b.id, connection_id=connection.id)
    with pytest.raises(IntegrationConnectionUnavailable):
        service.resolve_credentials(tenant_id=tenant_b.id, connection_id=connection.id, provider="SLACK")
    with pytest.raises(Exception):
        service.create(tenant_id=tenant_a.id, provider="SLACK", name="Inline secret", credential_id=credential_a.id, configuration={"token": "must-not-persist"})
    service.disable(tenant_id=tenant_a.id, connection_id=connection.id, correlation_id="corr-disable")
    with pytest.raises(IntegrationConnectionUnavailable):
        service.resolve_credentials(tenant_id=tenant_a.id, connection_id=connection.id, provider="SLACK")
    service.enable(tenant_id=tenant_a.id, connection_id=connection.id)
    assert service.update(tenant_id=tenant_a.id, connection_id=connection.id, name="Sales ops").name == "Sales ops"
    CredentialService(db).revoke(tenant_id=tenant_a.id, credential_id=credential_a.id)
    with pytest.raises(IntegrationConnectionUnavailable):
        service.resolve_credentials(tenant_id=tenant_a.id, connection_id=connection.id, provider="SLACK")
    events = db.query(AuditEvent).filter_by(entity_type="integration", entity_id=connection.id).all()
    assert {event.event_type for event in events} >= {"integration_created", "integration_updated", "integration_enabled", "integration_disabled"}
    assert all("slack-secret" not in json.dumps(event.event_metadata) for event in events)
    with pytest.raises(Exception, match="CREDENTIAL_IN_USE"):
        CredentialService(db).delete(tenant_id=tenant_a.id, credential_id=credential_a.id)
    service.delete(tenant_id=tenant_a.id, connection_id=connection.id)
    CredentialService(db).delete(tenant_id=tenant_a.id, credential_id=credential_a.id)


def test_connection_health_test_uses_mocked_slack_transport(integration_db) -> None:
    db, _factory = integration_db
    tenant, _ = seed_tenant(db, "Health")
    credential = create_credential(db, tenant.id)
    connection = IntegrationService(db).create(tenant_id=tenant.id, provider="SLACK", name="Health connection", credential_id=credential.id)
    seen_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers["authorization"])
        return httpx.Response(200, json={"ok": True, "team": "Private team", "user": "Secret user"})

    registry = IntegrationRegistry([SlackIntegration(httpx.MockTransport(handler))])
    checked = IntegrationService(db, registry).test(tenant_id=tenant.id, connection_id=connection.id, correlation_id="health-corr")
    response = IntegrationService.metadata(checked)
    assert response["health"]["status"] == "HEALTHY"
    assert seen_auth == ["Bearer slack-secret"]
    assert "Private team" not in json.dumps(response)
    assert "slack-secret" not in json.dumps(response)


def test_integration_api_metadata_and_cross_tenant_access(integration_db, monkeypatch) -> None:
    db, _factory = integration_db
    tenant_a, _ = seed_tenant(db, "ApiA")
    tenant_b, _ = seed_tenant(db, "ApiB")
    credential_a = create_credential(db, tenant_a.id)
    credential_b = create_credential(db, tenant_b.id)
    from app.main import app

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)
    try:
        created = client.post("/api/v1/integrations", headers={"X-Tenant-ID": tenant_a.id}, json={"provider": "SLACK", "name": "API connection", "credential_id": credential_a.id})
        assert created.status_code == 201
        connection_id = created.json()["id"]
        assert "secret_ciphertext" not in created.text and "slack-secret" not in created.text
        catalog = client.get("/api/v1/integrations", headers={"X-Tenant-ID": tenant_a.id}).json()
        assert {item["provider"] for item in catalog["providers"]} >= {"SLACK", "GOOGLE_SHEETS", "HUBSPOT", "GMAIL", "SALESFORCE"}
        assert client.get(f"/api/v1/integrations/{connection_id}", headers={"X-Tenant-ID": tenant_b.id}).status_code == 404
        cross_credential = client.post("/api/v1/integrations", headers={"X-Tenant-ID": tenant_a.id}, json={"provider": "SLACK", "name": "Cross reference", "credential_id": credential_b.id})
        assert cross_credential.status_code == 404
        disabled = client.post(f"/api/v1/integrations/{connection_id}/disable", headers={"X-Tenant-ID": tenant_a.id})
        assert disabled.json()["status"] == "DISABLED"
        enabled = client.post(f"/api/v1/integrations/{connection_id}/enable", headers={"X-Tenant-ID": tenant_a.id})
        assert enabled.json()["status"] == "ACTIVE"
        assert client.delete(f"/api/v1/integrations/{connection_id}", headers={"X-Tenant-ID": tenant_a.id}).status_code == 204
    finally:
        app.dependency_overrides.clear()


def test_slack_action_runs_through_durable_worker_and_keeps_secrets_out_of_history(integration_db, caplog) -> None:
    db, session_factory = integration_db
    tenant, user = seed_tenant(db, "EndToEnd")
    credential = create_credential(db, tenant.id)
    connection = IntegrationService(db).create(tenant_id=tenant.id, provider="SLACK", name="Automation bot", credential_id=credential.id)
    workflow = WorkflowService(db).create_workflow(
        tenant_id=tenant.id,
        name="Notify sales",
        description=None,
        created_by=user.id,
        definition={"trigger": {"type": "manual"}, "steps": [{"id": "notify", "type": "action", "action_type": "SLACK_SEND_MESSAGE", "action_version": "1", "config": {"connection_id": connection.id, "channel": "#sales", "message": "New high-value lead"}}]},
    )
    WorkflowService(db).publish_workflow(tenant.id, workflow.id)
    submitted = ManualTriggerService(db).submit(tenant_id=tenant.id, workflow_id=workflow.id, payload={"lead_id": "lead-7"}, correlation_id="manual-corr", request_id=None, idempotency_key="manual-lead-7")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer slack-secret"
        assert request.url.path == "/api/chat.postMessage"
        assert json.loads(request.content) == {"channel": "#sales", "text": "New high-value lead"}
        return httpx.Response(200, json={"ok": True, "ts": "1728123456.000100", "channel": "#sales"})

    slack = SlackIntegration(httpx.MockTransport(handler))

    def action_registry_factory(session):
        integration_service = IntegrationService(session, IntegrationRegistry([slack]))
        return create_default_action_registry(CredentialService(session), connection_provider=integration_service, integration_registry=integration_service.registry)

    worker = ExecutionWorker(session_factory, worker_id="test-worker", action_registry_factory=action_registry_factory)
    assert worker.run_once()
    db.expire_all()
    execution = db.query(WorkflowExecution).filter_by(id=submitted.execution.id).one()
    job = db.query(ExecutionJob).filter_by(execution_id=execution.id).one()
    step = db.query(WorkflowStepExecution).filter_by(execution_id=execution.id).one()
    assert execution.status == "SUCCEEDED"
    assert job.status == "SUCCEEDED"
    assert step.action_type == "SLACK_SEND_MESSAGE"
    assert step.output == {"message_id": "1728123456.000100", "status": "sent"}
    assert step.input["config"]["channel"] == "#sales"
    history = json.dumps([execution.error_message, step.input, step.output, step.action_metadata])
    assert "slack-secret" not in history
    assert "Bearer" not in history
    assert "slack-secret" not in caplog.text


def test_slack_provider_failure_is_safe_and_does_not_echo_provider_body() -> None:
    slack = SlackIntegration(httpx.MockTransport(lambda _request: httpx.Response(200, json={"ok": False, "error": "invalid_auth", "token": "leaked-token"})))
    from app.integrations.slack import IntegrationProviderError
    with pytest.raises(IntegrationProviderError) as exc_info:
        slack.send_message({"Authorization": "Bearer secret"}, channel="#ops", message="hello")
    assert str(exc_info.value) == "SLACK_PROVIDER_REJECTED"
    assert "leaked-token" not in str(exc_info.value)


def test_slack_action_validation_and_mocked_provider_failure_are_safe() -> None:
    with pytest.raises(Exception):
        SlackSendMessageInput(connection_id="conn-1", channel="", message="hello")

    class ConnectionProvider:
        def resolve_credentials(self, **_kwargs): return {"Authorization": "Bearer safe-token"}
        def record_usage(self, **_kwargs): return None

    action = SlackSendMessageAction(
        SlackIntegration(httpx.MockTransport(lambda _request: httpx.Response(200, json={"ok": False, "error": "invalid_auth", "access_token": "provider-secret"}))),
        ConnectionProvider(),
    )
    result = action.execute(
        ActionContext(tenant_id="tenant", execution_id="execution", workflow_id="workflow", workflow_version_id="version", node_id="notify", correlation_id="corr", trigger={}),
        SlackSendMessageInput(connection_id="connection", channel="#ops", message="hello"),
    )
    assert not result.success
    assert result.error.code == "SLACK_PROVIDER_REJECTED"
    assert "provider-secret" not in json.dumps(result.output) + json.dumps(result.metadata) + result.error.message


def test_workflow_validation_rejects_cross_tenant_integration_connection(integration_db) -> None:
    db, _factory = integration_db
    owner_tenant, owner = seed_tenant(db, "Owner")
    foreign_tenant, _foreign_owner = seed_tenant(db, "Foreign")
    foreign_credential = create_credential(db, foreign_tenant.id)
    foreign_connection = IntegrationService(db).create(tenant_id=foreign_tenant.id, provider="SLACK", name="Foreign Slack", credential_id=foreign_credential.id)
    workflow = WorkflowService(db).create_workflow(
        tenant_id=owner_tenant.id,
        name="Cross tenant integration",
        description=None,
        created_by=owner.id,
        definition={"trigger": {"type": "manual"}, "steps": [{"id": "notify", "type": "action", "action_type": "SLACK_SEND_MESSAGE", "config": {"connection_id": foreign_connection.id, "channel": "#ops", "message": "hello"}}]},
    )
    errors = WorkflowService(db).validate_current_version(owner_tenant.id, workflow.id)["errors"]
    assert "INTEGRATION_CONNECTION_UNAVAILABLE" in {item["code"] for item in errors}
