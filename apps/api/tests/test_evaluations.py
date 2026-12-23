from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.ai.contracts import ProviderStructuredResponse
from app.ai.registry import AIProviderRegistry
from app.ai.service import AIService
from fastapi.testclient import TestClient

from app.database import Base, get_db
from app.evaluation_schemas import EvaluationCaseDefinition
from app.main import app
from app.models import AuditEvent, EvaluationCase, EvaluationCaseResult, EvaluationDatasetVersion, EvaluationRun, Tenant
from app.services.evaluation_service import EvaluationService, classification_metrics, extraction_case_score
from app.worker import ExecutionWorker


class FakeProvider:
    name = "FAKE"
    version = "fake-v1"

    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.requests = []

    def generate_structured(self, request):
        self.requests.append(request)
        value = next(self.outputs)
        if isinstance(value, Exception):
            raise value
        return ProviderStructuredResponse(content=value, model=request.model, input_tokens=4, output_tokens=3)


def make_ai(provider):
    return AIService(AIProviderRegistry([provider]), provider_name="FAKE", model="eval-model", max_retries=0)


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    tenant_id = str(uuid4())
    session.add(Tenant(id=tenant_id, name="Eval tenant", slug=f"eval-{tenant_id[:8]}"))
    session.commit()
    yield session, tenant_id
    session.close()
    engine.dispose()


def class_case(key, expected):
    return EvaluationCaseDefinition(case_key=key, input={"text": f"Synthetic {key}", "labels": ["A", "B"]}, expected_output={"label": expected}, metadata={"fixture": "synthetic"})


def test_dataset_creation_versioning_and_tenant_scope(db):
    session, tenant_id = db
    service = EvaluationService(session, ai_service=make_ai(FakeProvider([])))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Intent", description="Synthetic cases", task_type="CLASSIFICATION", cases=[class_case("case-a", "A")])
    v1 = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    case_v1 = session.query(EvaluationCase).filter_by(dataset_version_id=v1.id).one()
    v2 = service.create_version(tenant_id=tenant_id, dataset_id=dataset.id, cases=[class_case("case-b", "B")])
    assert v2.version == 2 and dataset.version == 2
    assert session.query(EvaluationCase).filter_by(dataset_version_id=v1.id).one().id == case_v1.id
    with pytest.raises(PermissionError, match="TENANT_SCOPE_VIOLATION"):
        service.get_dataset(tenant_id="other", dataset_id=dataset.id)
    with pytest.raises(PermissionError, match="TENANT_SCOPE_VIOLATION"):
        service.create_run(tenant_id="other", dataset_version_id=v1.id)


def test_classification_scoring_macro_precision_recall_and_f1():
    metrics = classification_metrics(["A", "A", "B", "B"], ["A", "B", "B", "B"])
    assert metrics["accuracy"] == 0.75
    assert metrics["correct_cases"] == 3 and metrics["incorrect_cases"] == 1
    assert metrics["precision"] == pytest.approx((1 + 2 / 3) / 2)
    assert metrics["recall"] == pytest.approx(0.75)
    assert metrics["f1"] == pytest.approx((2 / 3 + 0.8) / 2)


def test_classification_run_lifecycle_and_quality_gate_boundary(db):
    session, tenant_id = db
    provider = FakeProvider([
        '{"label":"A","confidence":0.9,"explanation":"synthetic","signals":[]}',
        '{"label":"B","confidence":0.8,"explanation":"synthetic","signals":[]}',
        '{"label":"B","confidence":0.9,"explanation":"synthetic","signals":[]}',
        '{"label":"B","confidence":0.9,"explanation":"synthetic","signals":[]}',
    ])
    service = EvaluationService(session, ai_service=make_ai(provider))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Classification", description=None,
        task_type="CLASSIFICATION", cases=[class_case("a1", "A"), class_case("a2", "A"), class_case("b1", "B"), class_case("b2", "B")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    assert run.status == "QUEUED" and version.used_at is not None
    assert service.run_next(worker_id="worker-1")
    session.refresh(run)
    assert run.status == "SUCCEEDED" and run.score == pytest.approx(0.75)
    assert run.passed_cases == 3 and run.failed_cases == 1
    assert run.metrics["accuracy"] == pytest.approx(0.75)
    assert len(provider.requests) == 4
    gate = service.create_quality_gate(tenant_id=tenant_id, run_id=run.id, minimum_score=0.75)
    assert gate.status == "PASSED"
    failed = service.create_quality_gate(tenant_id=tenant_id, run_id=run.id, minimum_score=0.75001)
    assert failed.status == "FAILED" and failed.reason_code == "MINIMUM_SCORE_NOT_MET"


def test_invalid_output_is_separate_schema_failure_and_counts_as_incorrect(db):
    session, tenant_id = db
    provider = FakeProvider(['not-json'])
    service = EvaluationService(session, ai_service=make_ai(provider))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Bad output", description=None, task_type="CLASSIFICATION", cases=[class_case("only", "A")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    service.run_next(worker_id="worker")
    session.refresh(run)
    result = session.query(EvaluationCaseResult).filter_by(evaluation_run_id=run.id).one()
    assert run.status == "SUCCEEDED" and run.score == 0
    assert result.status == "SCHEMA_FAILED" and result.error_code == "AI_OUTPUT_INVALID"
    assert run.metrics["schema_validation_failures"] == 1
    assert result.validated_output is None


def test_extraction_field_scoring_handles_missing_and_wrong_values():
    assert extraction_case_score({"name": "Jane", "email": "jane@example.test", "company": "Acme"}, {"name": "Jane", "email": "wrong@example.test"}) == {
        "exact_field_matches": 1, "total_expected_fields": 3, "field_accuracy": pytest.approx(1 / 3)}


def test_extraction_run_validates_typed_output_and_scores_exact_fields(db):
    session, tenant_id = db
    provider = FakeProvider(['{"data":{"name":"Jane","email":"jane@example.test"},"confidence":0.9,"explanation":"synthetic"}'])
    service = EvaluationService(session, ai_service=make_ai(provider))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Extraction", description=None, task_type="EXTRACTION", cases=[
        EvaluationCaseDefinition(case_key="contact", input={"text": "name=Jane; email=jane@example.test", "schema": {"type": "object", "properties": {"name": {"type": "string"}, "email": {"type": "string"}}, "required": ["name", "email"]}}, expected_output={"name": "Jane", "email": "jane@example.test"})])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    service.run_next(worker_id="worker")
    session.refresh(run)
    assert run.status == "SUCCEEDED" and run.score == 1
    assert run.metrics["field_accuracy"] == 1 and run.metrics["exact_field_matches"] == 2


def test_provider_failure_is_safe_and_results_do_not_persist_prompts_or_raw_response(db):
    session, tenant_id = db
    from app.ai.base import AIProviderError
    provider = FakeProvider([AIProviderError("AI_PROVIDER_UNAVAILABLE", retryable=False)])
    service = EvaluationService(session, ai_service=make_ai(provider))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Provider failure", description=None, task_type="CLASSIFICATION", cases=[class_case("safe-case", "A")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    service.run_next(worker_id="worker")
    result = session.query(EvaluationCaseResult).filter_by(evaluation_run_id=run.id).one()
    assert result.status == "PROVIDER_FAILED" and result.error_code == "AI_PROVIDER_UNAVAILABLE"
    assert "Synthetic safe-case" not in json.dumps(result.metrics)
    assert "user_input" not in json.dumps(run.invocation_metadata)


def test_provider_retry_is_bounded_and_recorded_in_safe_metadata(db):
    session, tenant_id = db
    from app.ai.base import AIProviderError
    provider = FakeProvider([AIProviderError("AI_PROVIDER_UNAVAILABLE", retryable=True), '{"label":"A","confidence":0.9,"explanation":"synthetic","signals":[]}'])
    ai = AIService(AIProviderRegistry([provider]), provider_name="FAKE", model="eval-model", max_retries=1, sleeper=lambda _delay: None)
    service = EvaluationService(session, ai_service=ai)
    dataset = service.create_dataset(tenant_id=tenant_id, name="Retry", description=None, task_type="CLASSIFICATION", cases=[class_case("retry", "A")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    service.run_next(worker_id="worker")
    session.refresh(run)
    assert run.status == "SUCCEEDED" and run.score == 1
    assert run.invocation_metadata["attempts"] == 2
    assert len(provider.requests) == 2


def test_existing_worker_claims_and_executes_queued_evaluation(db):
    session, tenant_id = db
    provider = FakeProvider(['{"label":"A","confidence":0.9,"explanation":"synthetic","signals":[]}'])
    service = EvaluationService(session, ai_service=make_ai(provider))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Worker", description=None, task_type="CLASSIFICATION", cases=[class_case("worker", "A")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    session_factory = sessionmaker(bind=session.get_bind())
    worker = ExecutionWorker(session_factory=session_factory, worker_id="eval-worker", evaluation_service_factory=lambda worker_db: EvaluationService(worker_db, ai_service=make_ai(provider)))
    assert worker.run_once()
    session.refresh(run)
    assert run.status == "SUCCEEDED" and run.score == 1
    assert session.query(AuditEvent).filter_by(entity_id=run.id, event_type="evaluation_run_started").count() == 1


def test_stale_worker_run_is_retried_and_completed_without_duplicate_results(db):
    session, tenant_id = db
    provider = FakeProvider(['{"label":"A","confidence":0.9,"explanation":"synthetic","signals":[]}'])
    service = EvaluationService(session, ai_service=make_ai(provider), stale_seconds=60)
    dataset = service.create_dataset(tenant_id=tenant_id, name="Stale", description=None, task_type="CLASSIFICATION", cases=[class_case("stale", "A")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    run.status = "RUNNING"; run.attempts = 1; run.locked_by = "dead-worker"; run.locked_at = datetime.now(timezone.utc) - timedelta(hours=2)
    session.commit()
    assert service.run_next(worker_id="recovering-worker")
    session.refresh(run)
    assert run.status == "SUCCEEDED" and run.attempts == 2
    assert session.query(EvaluationCaseResult).filter_by(evaluation_run_id=run.id).count() == 1


def test_running_evaluation_cancellation_stops_at_case_boundary(db):
    session, tenant_id = db

    class CancellingProvider(FakeProvider):
        run_id = ""
        session = None

        def generate_structured(self, request):
            result = super().generate_structured(request)
            self.session.query(EvaluationRun).filter_by(id=self.run_id).update({EvaluationRun.cancel_requested_at: datetime.now(timezone.utc)})
            self.session.commit()
            return result

    provider = CancellingProvider([
        '{"label":"A","confidence":0.9,"explanation":"synthetic","signals":[]}',
        '{"label":"A","confidence":0.9,"explanation":"synthetic","signals":[]}',
    ])
    service = EvaluationService(session, ai_service=make_ai(provider))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Cancel in progress", description=None, task_type="CLASSIFICATION", cases=[class_case("one", "A"), class_case("two", "A")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    provider.run_id = run.id; provider.session = session
    service.run_next(worker_id="worker")
    session.refresh(run)
    assert run.status == "CANCELLED"
    assert session.query(EvaluationCaseResult).filter_by(evaluation_run_id=run.id).count() == 1


def test_local_demo_provider_runs_synthetic_cases_without_external_ai(monkeypatch, db):
    from app.config import settings

    session, tenant_id = db
    monkeypatch.setattr(settings, "ai_provider", "DEMO")
    monkeypatch.setattr(settings, "app_env", "development")
    cases = [
        EvaluationCaseDefinition(case_key="outage", input={"text": "Urgent production outage", "labels": ["HIGH_PRIORITY", "NORMAL"]}, expected_output={"label": "HIGH_PRIORITY"}),
        EvaluationCaseDefinition(case_key="routine", input={"text": "Please share the report", "labels": ["HIGH_PRIORITY", "NORMAL"]}, expected_output={"label": "NORMAL"}),
    ]
    service = EvaluationService(session)
    dataset = service.create_dataset(tenant_id=tenant_id, name="Local synthetic demo", description=None, task_type="CLASSIFICATION", cases=cases)
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    service.run_next(worker_id="demo-worker")
    session.refresh(run)
    assert run.provider == "DEMO" and run.status == "SUCCEEDED" and run.score == 1


def test_demo_provider_is_rejected_outside_development(monkeypatch):
    from app.config import settings
    from app.services.evaluation_service import create_evaluation_ai_service

    monkeypatch.setattr(settings, "ai_provider", "DEMO")
    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(ValueError, match="AI_DEMO_PROVIDER_NOT_ALLOWED"):
        create_evaluation_ai_service()


def test_dataset_rejects_secret_patterns_and_invalid_case_schema(db):
    session, tenant_id = db
    service = EvaluationService(session, ai_service=make_ai(FakeProvider([])))
    with pytest.raises(ValueError, match="EVALUATION_SECRET_REJECTED"):
        service.create_dataset(tenant_id=tenant_id, name="Secret", description=None, task_type="CLASSIFICATION", cases=[
            EvaluationCaseDefinition(case_key="bad", input={"text": "safe", "labels": ["A", "B"], "context": {"api_key": "secret-value"}}, expected_output={"label": "A"})])
    with pytest.raises(ValueError):
        service.create_dataset(tenant_id=tenant_id, name="Invalid", description=None, task_type="CLASSIFICATION", cases=[
            EvaluationCaseDefinition(case_key="bad-schema", input={"text": "safe", "labels": ["A"]}, expected_output={"label": "A"})])


def test_cancellation_of_queued_run_and_incomplete_run_gate_rejected(db):
    session, tenant_id = db
    service = EvaluationService(session, ai_service=make_ai(FakeProvider([])))
    dataset = service.create_dataset(tenant_id=tenant_id, name="Cancelled", description=None, task_type="CLASSIFICATION", cases=[class_case("case", "A")])
    version = session.query(EvaluationDatasetVersion).filter_by(dataset_id=dataset.id).one()
    run = service.create_run(tenant_id=tenant_id, dataset_version_id=version.id)
    cancelled = service.cancel(tenant_id=tenant_id, run_id=run.id)
    assert cancelled.status == "CANCELLED"
    with pytest.raises(ValueError, match="EVALUATION_RUN_NOT_COMPLETE"):
        service.create_quality_gate(tenant_id=tenant_id, run_id=run.id, minimum_score=0.5)


def test_evaluation_api_tenant_scope_and_async_submission(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'evaluation-api.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    tenant_id = str(uuid4())
    session.add(Tenant(id=tenant_id, name="API tenant", slug=f"api-{tenant_id[:8]}"))
    session.commit()

    def override_db():
        yield session

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        headers = {"X-Tenant-ID": tenant_id}
        created = client.post("/api/v1/evaluations/datasets", headers=headers, json={
            "name": "API synthetic", "task_type": "CLASSIFICATION", "cases": [
                {"case_key": "synthetic", "input": {"text": "A synthetic case", "labels": ["A", "B"]}, "expected_output": {"label": "A"}}]})
        assert created.status_code == 201
        version_id = created.json()["versions"][0]["id"]
        run_response = client.post("/api/v1/evaluations/runs", headers=headers, json={"dataset_version_id": version_id})
        assert run_response.status_code == 202 and run_response.json()["status"] == "QUEUED"
        run_id = run_response.json()["id"]
        foreign_run = client.get(f"/api/v1/evaluations/runs/{run_id}", headers={"X-Tenant-ID": "another-tenant"})
        missing_run = client.get(f"/api/v1/evaluations/runs/{uuid4()}", headers={"X-Tenant-ID": "another-tenant"})
        assert foreign_run.status_code == 404
        assert missing_run.status_code == 404
        assert foreign_run.json()["error"]["code"] == missing_run.json()["error"]["code"]
        foreign_dataset = client.get(f"/api/v1/evaluations/datasets/{created.json()['id']}", headers={"X-Tenant-ID": "another-tenant"})
        missing_dataset = client.get(f"/api/v1/evaluations/datasets/{uuid4()}", headers={"X-Tenant-ID": "another-tenant"})
        assert foreign_dataset.status_code == 404
        assert missing_dataset.status_code == 404
        assert foreign_dataset.json()["error"]["code"] == missing_dataset.json()["error"]["code"]
        assert client.get(f"/api/v1/evaluations/runs/{run_id}/results", headers={"X-Tenant-ID": "another-tenant"}).status_code == 404
        assert client.post(f"/api/v1/evaluations/runs/{run_id}/cancel", headers={"X-Tenant-ID": "another-tenant"}).status_code == 404
        assert client.post("/api/v1/evaluations/quality-gates", headers={"X-Tenant-ID": "another-tenant"}, json={"evaluation_run_id": run_id, "minimum_score": 0.5}).status_code == 404
        assert client.get("/api/v1/evaluations/runs", headers={"X-Tenant-ID": "another-tenant"}).json()["items"] == []
    finally:
        app.dependency_overrides.clear()
        session.close()
        engine.dispose()
