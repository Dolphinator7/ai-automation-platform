from __future__ import annotations

import json
import socket
import threading
import time
from uuid import uuid4

import httpx
import pytest
from http.server import BaseHTTPRequestHandler, HTTPServer
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.actions.base import ActionContext
from app.actions.defaults import create_default_action_registry
from app.actions.http_request import HttpRequestAction, HttpRequestInput, safe_action_input_summary, validate_target_url
from app.actions.registry import ActionRegistry, UnknownActionError
from app.actions.variables import VariableResolutionError, resolve_variables
from app.database import Base
from app.models import Tenant, User, Workflow, WorkflowStepExecution, WorkflowVersion
from app.services.workflow_execution import WorkflowExecutionService
from app.workflow_validation import WorkflowValidationError, validate_workflow_definition


PUBLIC_RESOLUTION = lambda _host: ["93.184.216.34"]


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


def context(**kwargs) -> ActionContext:
    values = {
        "tenant_id": "tenant-1",
        "execution_id": "execution-1",
        "workflow_id": "workflow-1",
        "workflow_version_id": "version-1",
        "node_id": "http_request",
        "correlation_id": "correlation-1",
        "trigger": {"email": "lead@example.com"},
    }
    values.update(kwargs)
    return ActionContext(**values)


def action_result(action: HttpRequestAction, **inputs):
    return action.execute(context(), HttpRequestInput.model_validate(inputs))


def seed_workflow(session, steps: list[dict]) -> tuple[Tenant, Workflow, WorkflowVersion]:
    tenant_id = str(uuid4())
    tenant = Tenant(id=tenant_id, name="Acme", slug=f"acme-{tenant_id[:8]}", status="ACTIVE")
    user = User(
        id=str(uuid4()),
        tenant_id=tenant_id,
        email=f"owner-{tenant_id[:8]}@example.com",
        display_name="Owner",
        role="OWNER",
        status="ACTIVE",
    )
    workflow = Workflow(
        id=str(uuid4()),
        tenant_id=tenant_id,
        name="Webhook to HTTP",
        description="Action execution test",
        status="ACTIVE",
        created_by=user.id,
    )
    version = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow.id,
        version=1,
        definition={"trigger": {"type": "webhook"}, "steps": steps},
        created_by=user.id,
    )
    session.add_all([tenant, user, workflow, version])
    session.commit()
    workflow.current_version_id = version.id
    session.commit()
    return tenant, workflow, version


def test_action_registry_resolves_http_request() -> None:
    registry = create_default_action_registry()
    action = registry.resolve("http_request")
    assert action.type == "HTTP_REQUEST"
    assert action.input_schema is HttpRequestInput
    assert action.output_schema.__name__ == "HttpRequestOutput"


def test_action_registry_rejects_unknown_action_safely() -> None:
    with pytest.raises(UnknownActionError, match="ACTION_TYPE_UNKNOWN"):
        ActionRegistry().resolve("NO_SUCH_ACTION")


def test_workflow_validation_accepts_http_request_action() -> None:
    definition = {
        "trigger": {"type": "webhook"},
        "steps": [{"id": "lookup", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/leads"}}],
    }
    assert validate_workflow_definition(definition) == definition


def test_approval_policy_is_typed_and_restricted_to_supported_action():
    definition = {"trigger": {"type": "webhook"}, "steps": [{"id": "send", "type": "action", "action_type": "SLACK_SEND_MESSAGE", "config": {"connection_id": "conn", "channel": "#ops", "message": "hello"}, "approval": {"requires_approval": True, "risk_level": "CRITICAL"}}]}
    assert validate_workflow_definition(definition, validate_actions=False) == definition
    invalid = {**definition, "steps": [{**definition["steps"][0], "approval": {"requires_approval": True, "risk_level": "UNSAFE"}}]}
    with pytest.raises(WorkflowValidationError, match="risk level"):
        validate_workflow_definition(invalid, validate_actions=False)


def test_workflow_validation_rejects_inline_secret_headers() -> None:
    definition = {
        "trigger": {"type": "webhook"},
        "steps": [
            {
                "id": "lookup",
                "type": "HTTP_REQUEST",
                "config": {"url": "https://api.example.com/leads", "headers": {"Authorization": "Bearer inline"}},
            }
        ],
    }
    with pytest.raises(WorkflowValidationError, match="must use a credential reference"):
        validate_workflow_definition(definition)
    with pytest.raises(WorkflowValidationError, match="must use a credential reference"):
        validate_workflow_definition(definition, validate_actions=False)


def test_get_request_sends_headers_and_query_parameters() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.params["page"] == "2"
        assert request.headers["x-client"] == "atlasops"
        return httpx.Response(200, json={"ok": True})

    action = HttpRequestAction(transport=httpx.MockTransport(handler), resolver=PUBLIC_RESOLUTION)
    result = action_result(
        action,
        url="https://api.example.com/leads",
        query_params={"page": 2},
        headers={"X-Client": "atlasops"},
    )

    assert result.success
    assert result.status_code == 200
    assert result.output == {"status_code": 200, "body": {"ok": True}}


def test_post_request_sends_json_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.headers["content-type"] == "application/json"
        assert json.loads(request.content) == {"email": "lead@example.com"}
        return httpx.Response(201, json={"created": True})

    action = HttpRequestAction(transport=httpx.MockTransport(handler), resolver=PUBLIC_RESOLUTION)
    result = action_result(
        action,
        url="https://api.example.com/leads",
        method="POST",
        json_body={"email": "lead@example.com"},
    )

    assert result.success
    assert result.status_code == 201
    assert result.output["body"] == {"created": True}


def test_request_total_timeout_is_enforced() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        time.sleep(0.02)
        return httpx.Response(200, json={"late": True})

    action = HttpRequestAction(transport=httpx.MockTransport(handler), resolver=PUBLIC_RESOLUTION)
    result = action_result(action, url="https://api.example.com/slow", timeout_seconds=0.005)

    assert not result.success
    assert result.error.code == "HTTP_REQUEST_TIMEOUT"


def test_response_size_limit_is_enforced() -> None:
    action = HttpRequestAction(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=b"x" * 32)),
        resolver=PUBLIC_RESOLUTION,
        max_response_bytes=16,
    )
    result = action_result(action, url="https://api.example.com/large")

    assert not result.success
    assert result.error.code == "HTTP_RESPONSE_TOO_LARGE"


def test_retry_policy_retries_transient_status_then_succeeds() -> None:
    calls = 0
    delays: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503 if calls == 1 else 200, json={"attempt": calls})

    action = HttpRequestAction(
        transport=httpx.MockTransport(handler),
        resolver=PUBLIC_RESOLUTION,
        sleeper=delays.append,
    )
    result = action_result(action, url="https://api.example.com/retry", retry_count=2)

    assert result.success
    assert calls == 2
    assert result.retry_count == 1
    assert delays == [0.1]


def test_non_retryable_client_error_is_not_retried() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": "bad request"})

    action = HttpRequestAction(transport=httpx.MockTransport(handler), resolver=PUBLIC_RESOLUTION)
    result = action_result(action, url="https://api.example.com/rejected", retry_count=3)

    assert not result.success
    assert result.error.code == "HTTP_RESPONSE_ERROR"
    assert result.status_code == 400
    assert calls == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/admin",
        "http://127.0.0.1/admin",
        "http://0.0.0.0/admin",
        "http://printer.local/status",
    ],
)
def test_ssrf_blocks_localhost_and_internal_hostnames(url: str) -> None:
    with pytest.raises(ValueError, match="HTTP_URL_BLOCKED"):
        validate_target_url(url, PUBLIC_RESOLUTION)


def test_ssrf_blocks_private_ipv4_addresses() -> None:
    with pytest.raises(ValueError, match="HTTP_URL_BLOCKED"):
        validate_target_url("http://10.1.2.3/private", PUBLIC_RESOLUTION)


def test_ssrf_blocks_loopback_ipv6_addresses() -> None:
    with pytest.raises(ValueError, match="HTTP_URL_BLOCKED"):
        validate_target_url("http://[::1]/private", PUBLIC_RESOLUTION)


def test_ssrf_blocks_dns_names_resolving_to_private_addresses() -> None:
    with pytest.raises(ValueError, match="HTTP_URL_BLOCKED"):
        validate_target_url("https://api.example.com", lambda _host: ["10.0.0.8"])


def test_ssrf_connection_uses_the_validated_dns_address(monkeypatch) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.request_host = self.headers["Host"]
            body = b"pinned-address"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    original_getaddrinfo = socket.getaddrinfo
    connection_hosts: list[str] = []

    def resolve_pinned_ip(host, port, *args, **kwargs):
        connection_hosts.append(host)
        if host == "93.184.216.34":
            return original_getaddrinfo("127.0.0.1", port, *args, **kwargs)
        return original_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_pinned_ip)
    action = HttpRequestAction(resolver=lambda _host: ["93.184.216.34"])
    try:
        result = action_result(action, url=f"http://api.example.com:{server.server_port}/")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert result.success
    assert result.output["body"] == "pinned-address"
    assert connection_hosts == ["93.184.216.34"]
    assert server.request_host == f"api.example.com:{server.server_port}"


def test_sensitive_headers_are_not_persisted_in_action_summary() -> None:
    summary = safe_action_input_summary(
        HttpRequestInput.model_construct(
            url="https://api.example.com/private?token=secret",
            headers={"Authorization": "Bearer secret", "X-Client": "integration"},
            json_body={"private": "request body"},
        )
    )

    serialized = json.dumps(summary)
    assert summary["header_names"] == ["Authorization", "X-Client"]
    assert summary["query_param_names"] == []
    assert "secret" not in serialized
    assert "request body" not in serialized


def test_action_failure_is_structured_and_does_not_expose_response_body() -> None:
    action = HttpRequestAction(
        transport=httpx.MockTransport(lambda _request: httpx.Response(401, content=b"token=private")),
        resolver=PUBLIC_RESOLUTION,
    )
    result = action_result(action, url="https://api.example.com/unauthorized")

    assert not result.success
    assert result.error.code == "HTTP_RESPONSE_ERROR"
    assert result.error.message == "The HTTP endpoint returned an error response."
    assert "private" not in json.dumps(result.output)


def test_variable_resolution_is_restricted_and_supports_workflow_context() -> None:
    action_context = context(
        step_outputs={"lookup": {"body": {"id": "lead-7"}}},
        workflow={"id": "workflow-1", "version": 2},
    )
    resolved = resolve_variables(
        {
            "url": "https://api.example.com/leads/{{steps.lookup.body.id}}",
            "email": "{{trigger.email}}",
            "version": "{{workflow.version}}",
        },
        action_context,
    )

    assert resolved == {
        "url": "https://api.example.com/leads/lead-7",
        "email": "lead@example.com",
        "version": 2,
    }
    with pytest.raises(VariableResolutionError):
        resolve_variables("{{__import__('os').system('whoami')}}", action_context)


def test_workflow_executes_multiple_http_actions_in_order_and_records_metadata(db_session) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/lookup":
            return httpx.Response(200, json={"id": "lead-7"})
        return httpx.Response(200, json={"sent": request.url.path.endswith("lead-7")})

    action_registry = ActionRegistry([
        HttpRequestAction(transport=httpx.MockTransport(handler), resolver=PUBLIC_RESOLUTION, sleeper=lambda _delay: None)
    ])
    tenant, workflow, version = seed_workflow(
        db_session,
        [
            {"id": "lookup", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/lookup"}},
            {
                "id": "notify",
                "type": "action",
                "action_type": "HTTP_REQUEST",
                "config": {
                    "method": "POST",
                    "url": "https://api.example.com/notify/{{steps.lookup.body.id}}",
                    "json_body": {"email": "{{trigger.email}}"},
                },
            },
        ],
    )
    service = WorkflowExecutionService(db_session, action_registry=action_registry)
    execution = service.enqueue_execution(
        tenant_id=tenant.id,
        workflow_id=workflow.id,
        trigger_type="webhook",
        correlation_id="corr-action-1",
        payload={"email": "lead@example.com"},
    )

    final_execution = service.execute_execution(execution.id, tenant_id=tenant.id)
    step_runs = db_session.query(WorkflowStepExecution).filter_by(execution_id=execution.id).order_by(WorkflowStepExecution.started_at).all()

    assert final_execution.status == "COMPLETED"
    assert requests == ["/lookup", "/notify/lead-7"]
    assert [step.action_type for step in step_runs] == ["HTTP_REQUEST", "HTTP_REQUEST"]
    assert all(step.http_status_code == 200 for step in step_runs)
    assert all(step.duration_ms is not None for step in step_runs)
    assert all(step.action_metadata["action_type"] == "HTTP_REQUEST" for step in step_runs)
    assert step_runs[1].output["body"] == {"sent": True}
    assert step_runs[0].input["config"]["json_body_present"] is False
    assert step_runs[1].input["config"]["json_body_present"] is True
    assert "lead@example.com" not in json.dumps([step.input for step in step_runs])
    assert version.id == final_execution.workflow_version_id


def test_unknown_action_fails_execution_and_stops_later_steps(db_session) -> None:
    tenant, workflow, _version = seed_workflow(
        db_session,
        [
            {"id": "unknown", "type": "action", "action_type": "NOT_REGISTERED", "config": {}},
            {"id": "never", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/never"}},
        ],
    )
    service = WorkflowExecutionService(db_session, action_registry=ActionRegistry())
    execution = service.enqueue_execution(tenant.id, workflow.id, trigger_type="webhook", payload={})

    final_execution = service.execute_execution(execution.id, tenant.id)
    step_runs = db_session.query(WorkflowStepExecution).filter_by(execution_id=execution.id).all()

    assert final_execution.status == "FAILED"
    assert final_execution.error_code == "ACTION_TYPE_UNKNOWN"
    assert len(step_runs) == 1
    assert step_runs[0].error_code == "ACTION_TYPE_UNKNOWN"


class TestCredentialProvider:
    def resolve(self, *, tenant_id: str, credential_id: str) -> dict[str, str]:
        assert tenant_id == "tenant-1"
        assert credential_id == "crm-main"
        return {"Authorization": "Bearer secret-value"}


def test_credential_reference_injects_secret_without_exposing_it_in_metadata() -> None:
    seen_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers["authorization"])
        return httpx.Response(200, json={"ok": True})

    action = HttpRequestAction(
        credential_provider=TestCredentialProvider(),
        transport=httpx.MockTransport(handler),
        resolver=PUBLIC_RESOLUTION,
    )
    result = action.execute(
        context(),
        HttpRequestInput(url="https://api.example.com", credential_id="crm-main"),
    )

    assert result.success
    assert seen_headers == ["Bearer secret-value"]
    assert "secret-value" not in json.dumps(result.metadata)
