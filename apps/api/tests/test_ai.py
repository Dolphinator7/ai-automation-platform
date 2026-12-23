from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.actions.ai import AIClassifyAction, AIClassifyInput, AIExtractAction, AIExtractInput
from app.actions.base import ActionContext, ActionResult
from app.actions.defaults import create_default_action_registry
from app.actions.defaults import create_default_action_registry
from app.actions.registry import ActionRegistry
from app.ai.base import AIProviderError
from app.ai.contracts import ProviderStructuredResponse
from app.ai.providers.openai_compatible import OpenAICompatibleProvider
from app.ai.registry import AIProviderRegistry, UnknownAIProvider
from app.ai.service import AIService
from app.database import Base
from app.models import Tenant, User, Workflow, WorkflowStepExecution, WorkflowVersion
from app.services.workflow_execution import WorkflowExecutionService
from app.workflow_validation import WorkflowValidationError, validate_workflow_definition


class FakeProvider:
    name = "FAKE"
    version = "fake-v1"

    def __init__(self, responses: list[str | Exception]):
        self.responses = list(responses)
        self.requests = []

    def generate_structured(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return ProviderStructuredResponse(content=response, model=request.model, input_tokens=11, output_tokens=7)


class MarkerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarkerAction:
    type = "MARKER"
    version = "1"
    input_schema = MarkerInput
    output_schema = MarkerInput

    def __init__(self):
        self.called = False

    def execute(self, context, action_input):
        self.called = True
        assert context.step_outputs["classify"]["label"] == "HIGH_PRIORITY"
        return ActionResult(success=True, output={"continued": True}, metadata={"action_type": self.type})


def context(**overrides) -> ActionContext:
    values = {
        "tenant_id": "tenant-ai",
        "execution_id": "execution-ai",
        "workflow_id": "workflow-ai",
        "workflow_version_id": "version-ai",
        "node_id": "classify",
        "correlation_id": "corr-ai-001",
        "trigger": {"email": "person@example.com"},
    }
    values.update(overrides)
    return ActionContext(**values)


def classify_json(**overrides) -> str:
    return json.dumps({"label": "HIGH_PRIORITY", "confidence": 0.91, "explanation": "Production outage reported.", "signals": ["production", "outage"], **overrides})


def ai_service(provider: FakeProvider, *, retry_count: int = 1, sleeper=lambda _seconds: None) -> AIService:
    return AIService(AIProviderRegistry([provider]), provider_name="fake", model="test-model", max_retries=retry_count, sleeper=sleeper)


def test_provider_registry_registers_resolves_and_rejects_unknown() -> None:
    provider = FakeProvider([])
    registry = AIProviderRegistry([provider])
    assert registry.get("fake") is provider
    with pytest.raises(UnknownAIProvider, match="AI_PROVIDER_UNKNOWN"):
        registry.get("unregistered")
    with pytest.raises(ValueError, match="AI_PROVIDER_ALREADY_REGISTERED"):
        registry.register(provider)


def test_ai_service_retries_retryable_timeout_with_bounded_backoff_and_metadata() -> None:
    provider = FakeProvider([TimeoutError(), classify_json()])
    delays = []
    timestamps = iter([1.0, 1.25])
    service = AIService(AIProviderRegistry([provider]), provider_name="fake", model="test-model", sleeper=delays.append, clock=lambda: next(timestamps))
    result = service.invoke(system_instruction="classify", user_input="input", response_schema={"type": "object"}, correlation_id="corr-1")
    assert result.attempts == 2
    assert result.latency_ms == 250
    assert result.provider == "FAKE" and result.provider_version == "fake-v1"
    assert result.input_tokens == 11 and result.output_tokens == 7
    assert delays == [0.25]
    assert provider.requests[0].correlation_id == "corr-1"
    assert provider.requests[0].model == "test-model"


def test_ai_service_stops_after_configured_retry_limit() -> None:
    provider = FakeProvider([AIProviderError("AI_PROVIDER_UNAVAILABLE", retryable=True)] * 5)
    delays = []
    with pytest.raises(AIProviderError, match="AI_PROVIDER_UNAVAILABLE"):
        ai_service(provider, retry_count=2, sleeper=delays.append).invoke(system_instruction="safe", user_input="x", response_schema={}, correlation_id="corr")
    assert len(provider.requests) == 3
    assert len(delays) == 2


def test_ai_service_maps_provider_failure_to_safe_error_with_attempt_metadata() -> None:
    service = ai_service(FakeProvider([AIProviderError("AI_PROVIDER_REJECTED")]), retry_count=0)
    with pytest.raises(AIProviderError, match="AI_PROVIDER_REJECTED") as raised:
        service.invoke(system_instruction="safe", user_input="x", response_schema={}, correlation_id="corr")
    assert raised.value.provider == "FAKE"
    assert raised.value.model == "test-model"
    assert raised.value.attempts == 1


def test_ai_service_unknown_provider_failure_is_safe() -> None:
    service = AIService(AIProviderRegistry(), provider_name="missing", model="test", max_retries=0)
    with pytest.raises(AIProviderError, match="AI_PROVIDER_UNKNOWN"):
        service.invoke(system_instruction="safe", user_input="x", response_schema={}, correlation_id="corr")


def test_invalid_optional_ai_endpoint_does_not_break_other_action_registry_entries(monkeypatch) -> None:
    from app.config import settings
    monkeypatch.setattr(settings, "ai_base_url", "http://invalid.example/v1")
    registry = create_default_action_registry()
    assert registry.contains("HTTP_REQUEST")
    assert registry.contains("AI_CLASSIFY")
    result = registry.resolve("AI_CLASSIFY").execute(context(), AIClassifyInput(text="safe", labels=["A", "B"]))
    assert not result.success and result.error.code == "AI_PROVIDER_UNKNOWN"


def test_openai_adapter_uses_only_configured_api_key_and_correlation_header() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"model": "test-model-v2", "choices": [{"message": {"content": '{"ok":true}'}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}})

    provider = OpenAICompatibleProvider(api_key="server-only-secret", base_url="https://llm.example/v1", transport=httpx.MockTransport(handler))
    from app.ai.contracts import StructuredAIRequest
    response = provider.generate_structured(StructuredAIRequest(model="test-model", system_instruction="do", user_input="data", response_schema={"type": "object"}, correlation_id="corr-provider"))
    assert seen[0].headers["authorization"] == "Bearer server-only-secret"
    assert seen[0].headers["x-client-request-id"] == "corr-provider"
    assert "data" in seen[0].content.decode()
    assert response.model == "test-model-v2" and response.input_tokens == 3


def test_openai_adapter_maps_timeout_and_http_failure_without_raw_provider_details() -> None:
    provider = OpenAICompatibleProvider(
        api_key="server-secret",
        base_url="https://llm.example/v1",
        transport=httpx.MockTransport(lambda _request: (_ for _ in ()).throw(httpx.ReadTimeout("sensitive transport detail"))),
    )
    from app.ai.contracts import StructuredAIRequest
    request = StructuredAIRequest(model="test-model", system_instruction="do", user_input="data", response_schema={}, correlation_id="corr")
    with pytest.raises(AIProviderError, match="AI_PROVIDER_TIMEOUT") as raised:
        provider.generate_structured(request)
    assert raised.value.retryable
    assert "sensitive transport detail" not in str(raised.value)

    rejected = OpenAICompatibleProvider(api_key="server-secret", transport=httpx.MockTransport(lambda _request: httpx.Response(401, text="key rejected: server-secret")))
    with pytest.raises(AIProviderError, match="AI_PROVIDER_REJECTED") as rejected_error:
        rejected.generate_structured(request)
    assert "server-secret" not in str(rejected_error.value)

    with pytest.raises(ValueError, match="AI_PROVIDER_ENDPOINT_INVALID"):
        OpenAICompatibleProvider(api_key="server-secret", base_url="http://llm.example/v1")


def test_openai_adapter_rejects_oversized_stream_chunk_before_accumulating() -> None:
    from app.ai.contracts import StructuredAIRequest
    from app.ai.providers.openai_compatible import MAX_PROVIDER_RESPONSE_BYTES

    provider = OpenAICompatibleProvider(
        api_key="server-secret",
        base_url="https://llm.example/v1",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                stream=httpx.ByteStream(b"x" * (MAX_PROVIDER_RESPONSE_BYTES + 1)),
            )
        ),
    )
    request = StructuredAIRequest(
        model="test-model",
        system_instruction="do",
        user_input="data",
        response_schema={},
        correlation_id="corr",
    )

    with pytest.raises(AIProviderError, match="AI_OUTPUT_TOO_LARGE"):
        provider.generate_structured(request)


def test_ai_classify_validates_allowed_labels_and_emits_safe_metadata() -> None:
    provider = FakeProvider([classify_json()])
    action = AIClassifyAction(ai_service(provider))
    result = action.execute(context(), AIClassifyInput(text="A production outage", labels=["HIGH_PRIORITY", "NORMAL"]))
    assert result.success
    assert result.output["label"] == "HIGH_PRIORITY"
    assert result.output["confidence"] == 0.91
    assert result.metadata["correlation_id"] == "corr-ai-001"
    assert result.metadata["provider"] == "FAKE"
    assert result.metadata["prompt_version"]
    assert "A production outage" not in json.dumps(result.metadata)
    assert "tenant_id" not in provider.requests[0].model_dump()


@pytest.mark.parametrize("body", ["not-json", '{"confidence":0.7}', classify_json(label="UNLISTED")])
def test_ai_classify_fails_safely_for_malformed_missing_or_invalid_label(body: str) -> None:
    action = AIClassifyAction(ai_service(FakeProvider([body])))
    result = action.execute(context(), AIClassifyInput(text="Some input", labels=["HIGH_PRIORITY", "NORMAL"]))
    assert not result.success
    assert result.error.code == "AI_OUTPUT_INVALID"
    assert "Some input" not in json.dumps(result.metadata)


def test_ai_classify_rejects_secret_shaped_labels_and_secret_shaped_model_output() -> None:
    with pytest.raises(ValidationError):
        AIClassifyInput(text="safe", labels=["HIGH_PRIORITY", "sk-abcdefghijklmnop1234"])
    leaked_output = classify_json(explanation="Bearer abcdefghijklmnopqrstuvwxyz")
    result = AIClassifyAction(ai_service(FakeProvider([leaked_output]))).execute(context(), AIClassifyInput(text="safe input", labels=["HIGH_PRIORITY", "NORMAL"]))
    assert not result.success and result.error.code == "AI_OUTPUT_INVALID"


def test_ai_extract_validates_schema_and_extracted_output() -> None:
    provider = FakeProvider(['{"data":{"ticket":"T-42"},"confidence":0.8,"explanation":"Ticket identifier found."}'])
    action = AIExtractAction(ai_service(provider))
    action_input = AIExtractInput.model_validate({"text": "Ticket T-42", "schema": {"type": "object", "properties": {"ticket": {"type": "string", "enum": ["T-42", "T-43"]}}, "required": ["ticket"]}})
    result = action.execute(context(), action_input)
    assert result.success and result.output["data"] == {"ticket": "T-42"}
    assert "Ticket T-42" not in json.dumps(action.safe_input_summary(action_input))

    reserved_name = AIExtractInput.model_validate({"text": "A value", "schema": {"type": "object", "properties": {"model_config": {"type": "string"}}}})
    reserved_result = AIExtractAction(ai_service(FakeProvider(['{"data":{"model_config":"value"},"confidence":0.9,"explanation":"found"}']))).execute(context(), reserved_name)
    assert reserved_result.success and reserved_result.output["data"] == {"model_config": "value"}


def test_ai_extract_rejects_invalid_schema_and_invalid_response_fields() -> None:
    with pytest.raises(ValidationError):
        AIExtractInput.model_validate({"text": "hello", "schema": {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["missing"]}})
    with pytest.raises(ValidationError):
        AIExtractInput.model_validate({"text": "hello", "schema": {"type": "object", "properties": {"x": {"type": "array"}}}})
    with pytest.raises(ValidationError):
        AIExtractInput.model_validate({"text": "hello", "schema": {"type": "object", "properties": {"access_token": {"type": "string"}}}})
    action_input = AIExtractInput.model_validate({"text": "hello", "schema": {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}})
    result = AIExtractAction(ai_service(FakeProvider(['{"data":{"x":"not-int"},"confidence":0.5,"explanation":"bad"}']))).execute(context(), action_input)
    assert not result.success and result.error.code == "AI_OUTPUT_INVALID"
    missing_required = AIExtractAction(ai_service(FakeProvider(['{"data":{},"confidence":0.5,"explanation":"absent"}']))).execute(context(), action_input)
    assert not missing_required.success and missing_required.error.code == "AI_OUTPUT_INVALID"


def test_ai_input_context_and_schema_limits_and_secret_rejection() -> None:
    with pytest.raises(ValidationError):
        AIClassifyInput(text="x" * 20_001, labels=["A", "B"])
    with pytest.raises(ValidationError):
        AIClassifyInput(text="safe", labels=["A", "B"], context={"authorization": "Bearer verysecretvalue"})
    with pytest.raises(ValidationError):
        AIClassifyInput(text="safe", labels=["A", "B"], context={"note": "Bearer abcdefghijklmnopqrstuvwxyz"})
    with pytest.raises(ValidationError):
        AIClassifyInput(text="safe", labels=["A", "B"], context={"note": "x" * 4_001})
    with pytest.raises(ValidationError):
        AIExtractInput.model_validate({"text": "hello", "schema": {"type": "object", "properties": {"x": {"type": "string"}}, "additionalProperties": True}})


def test_ai_service_rejects_oversized_provider_output() -> None:
    oversized = json.dumps({"result": "🙂" * 9_000}, ensure_ascii=False)
    with pytest.raises(AIProviderError, match="AI_OUTPUT_TOO_LARGE"):
        ai_service(FakeProvider([oversized]), retry_count=0).invoke(system_instruction="safe", user_input="x", response_schema={}, correlation_id="corr")


def test_workflow_validation_checks_ai_action_configuration() -> None:
    definition = {"trigger": {"type": "manual"}, "steps": [{"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "hello", "labels": ["A", "B"]}}]}
    assert validate_workflow_definition(definition) == definition
    invalid = {"trigger": {"type": "manual"}, "steps": [{"id": "extract", "type": "AI_EXTRACT", "config": {"text": "hello", "schema": {"type": "object", "properties": {"bad-key": {"type": "string"}}}}}]}
    with pytest.raises(WorkflowValidationError, match="AI_EXTRACT configuration is invalid"):
        validate_workflow_definition(invalid)


@pytest.fixture
def ai_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def seed_ai_workflow(session, steps: list[dict]):
    tenant_id = str(uuid4())
    tenant = Tenant(id=tenant_id, name="AI tenant", slug=f"ai-{tenant_id[:8]}", status="ACTIVE")
    user = User(id=str(uuid4()), tenant_id=tenant_id, email=f"ai-{tenant_id[:8]}@example.com", display_name="AI owner", role="OWNER", status="ACTIVE")
    workflow = Workflow(id=str(uuid4()), tenant_id=tenant_id, name="AI workflow", status="ACTIVE", created_by=user.id)
    version = WorkflowVersion(id=str(uuid4()), workflow_id=workflow.id, version=1, definition={"trigger": {"type": "manual"}, "steps": steps}, created_by=user.id)
    session.add_all([tenant, user, workflow, version])
    session.commit()
    workflow.current_version_id = version.id
    session.commit()
    return tenant, workflow


def test_ai_action_workflow_persists_metadata_and_continues_deterministically(ai_db) -> None:
    provider = FakeProvider([classify_json()])
    marker = MarkerAction()
    tenant, workflow = seed_ai_workflow(ai_db, [
        {"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "Production outage confidential customer note", "labels": ["HIGH_PRIORITY", "NORMAL"]}},
        {"id": "after", "type": "action", "action_type": "MARKER", "config": {}},
    ])
    service = WorkflowExecutionService(ai_db, action_registry=ActionRegistry([AIClassifyAction(ai_service(provider)), marker]))
    execution = service.enqueue_execution(tenant.id, workflow.id, trigger_type="manual", correlation_id="corr-flow-ai", payload={})
    final = service.execute_execution(execution.id, tenant.id)
    rows = ai_db.query(WorkflowStepExecution).filter_by(execution_id=execution.id).order_by(WorkflowStepExecution.started_at).all()
    assert final.status == "COMPLETED" and marker.called
    assert rows[0].output["label"] == "HIGH_PRIORITY"
    assert rows[0].action_metadata["correlation_id"] == "corr-flow-ai"
    assert rows[0].action_metadata["provider"] == "FAKE"
    assert "confidential customer note" not in json.dumps(rows[0].input)
    assert "confidential customer note" not in json.dumps(rows[0].action_metadata)


def test_invalid_ai_output_fails_workflow_before_deterministic_action(ai_db) -> None:
    marker = MarkerAction()
    tenant, workflow = seed_ai_workflow(ai_db, [
        {"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "Production outage", "labels": ["HIGH_PRIORITY", "NORMAL"]}},
        {"id": "after", "type": "action", "action_type": "MARKER", "config": {}},
    ])
    registry = ActionRegistry([AIClassifyAction(ai_service(FakeProvider(['{"label":"INVALID"}']))), marker])
    execution = WorkflowExecutionService(ai_db, action_registry=registry).enqueue_execution(tenant.id, workflow.id, trigger_type="manual", payload={})
    final = WorkflowExecutionService(ai_db, action_registry=registry).execute_execution(execution.id, tenant.id)
    row = ai_db.query(WorkflowStepExecution).filter_by(execution_id=execution.id).one()
    assert final.status == "FAILED" and final.error_code == "AI_OUTPUT_INVALID"
    assert row.status == "FAILED" and not marker.called


def test_provider_failure_fails_ai_step_with_safe_retry_metadata(ai_db) -> None:
    tenant, workflow = seed_ai_workflow(ai_db, [{"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "Production outage", "labels": ["HIGH_PRIORITY", "NORMAL"]}}])
    provider = FakeProvider([AIProviderError("AI_PROVIDER_UNAVAILABLE", retryable=True)])
    registry = ActionRegistry([AIClassifyAction(ai_service(provider, retry_count=0))])
    execution = WorkflowExecutionService(ai_db, action_registry=registry).enqueue_execution(tenant.id, workflow.id, trigger_type="manual", correlation_id="corr-failure", payload={})
    final = WorkflowExecutionService(ai_db, action_registry=registry).execute_execution(execution.id, tenant.id)
    row = ai_db.query(WorkflowStepExecution).filter_by(execution_id=execution.id).one()
    assert final.status == "FAILED" and final.error_code == "AI_PROVIDER_UNAVAILABLE"
    assert row.action_metadata["correlation_id"] == "corr-failure"
    assert row.action_metadata["provider"] == "FAKE"
    assert row.action_metadata["attempts"] == 1
