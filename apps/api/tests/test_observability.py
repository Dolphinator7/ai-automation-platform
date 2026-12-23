from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models import ErrorEvent, ExecutionJob, Tenant, User, WorkerHeartbeat, Workflow, WorkflowExecution
from app.observability.logging import StructuredJsonFormatter
from app.services.error_events import normalise_error_code
from app.services.observability import OperationalMetrics


def test_structured_logging_has_safe_shape_and_redacts_secrets() -> None:
    record = logging.LogRecord("test", logging.INFO, "", 0, "worker_started", (), None)
    record.event_type = "worker_started"
    record.worker_id = "worker-1"
    rendered = StructuredJsonFormatter().format(record)
    parsed = json.loads(rendered)
    assert parsed["event_type"] == "worker_started"
    assert parsed["worker_id"] == "worker-1"
    unsafe = logging.LogRecord("test", logging.INFO, "", 0, "prompt=%s", ("private customer prompt",), None)
    assert "private customer prompt" not in StructuredJsonFormatter().format(unsafe)
    token = logging.LogRecord("test", logging.INFO, "", 0, "token=sk-abcdefghijklmnopqrstuvwxyz", (), None)
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in StructuredJsonFormatter().format(token)


def test_worker_snapshot_detects_stale_worker() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    now = datetime.now(timezone.utc)
    session.add_all([
        WorkerHeartbeat(worker_id="healthy", status="HEALTHY", started_at=now - timedelta(hours=2), last_heartbeat_at=now, current_job_count=1, current_job_id="job-123", updated_at=now),
        WorkerHeartbeat(worker_id="stale", status="HEALTHY", last_heartbeat_at=now - timedelta(hours=1), current_job_count=0, updated_at=now),
    ])
    session.commit()
    snapshot = OperationalMetrics(session).worker_snapshot()
    assert snapshot["healthy"] == 1
    assert snapshot["stale"] == 1
    assert snapshot["active_jobs"] == 1
    healthy_item = next(item for item in snapshot["items"] if item["worker_id"] == "healthy")
    assert healthy_item["started_at"] is not None
    assert healthy_item["current_job_id"] == "job-123"
    session.close(); engine.dispose()


def test_summary_counts_execution_outcomes_and_trigger_types() -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    tenant_id = str(uuid4())
    user = User(id=str(uuid4()), tenant_id=tenant_id, email=f"{tenant_id}@example.test", display_name="Operator")
    workflow = Workflow(id=str(uuid4()), tenant_id=tenant_id, name="Demo", status="PUBLISHED", created_by=user.id)
    session.add_all([Tenant(id=tenant_id, name="Demo", slug=f"demo-{tenant_id[:8]}"), user, workflow])
    session.flush()
    executions = [
        WorkflowExecution(id=str(uuid4()), tenant_id=tenant_id, workflow_id=workflow.id, status="SUCCEEDED", trigger_type="webhook", correlation_id="c1", started_at=datetime.now(timezone.utc) - timedelta(seconds=2), completed_at=datetime.now(timezone.utc)),
        WorkflowExecution(id=str(uuid4()), tenant_id=tenant_id, workflow_id=workflow.id, status="FAILED", trigger_type="manual", correlation_id="c2", started_at=datetime.now(timezone.utc) - timedelta(seconds=4), completed_at=datetime.now(timezone.utc)),
        WorkflowExecution(id=str(uuid4()), tenant_id=tenant_id, workflow_id=workflow.id, status="RUNNING", trigger_type="manual", correlation_id="c3", started_at=datetime.now(timezone.utc)),
    ]
    session.add_all(executions)
    session.flush()
    session.add_all([
        ExecutionJob(id=str(uuid4()), tenant_id=tenant_id, execution_id=executions[0].id, status="SUCCEEDED", attempts=1),
        ExecutionJob(id=str(uuid4()), tenant_id=tenant_id, execution_id=executions[1].id, status="FAILED", attempts=3),
        ExecutionJob(id=str(uuid4()), tenant_id=tenant_id, execution_id=executions[2].id, status="RUNNING", attempts=2),
    ])
    session.commit()
    result = OperationalMetrics(session).summary(tenant_id)
    assert result["executions"]["total"] == 3
    assert result["executions"]["active"] == 1
    assert 2900 <= result["executions"]["average_duration_ms"] <= 3100
    assert result["executions"]["succeeded"] == 1
    assert result["executions"]["failed"] == 1
    assert result["queue"]["jobs_claimed"] == 6
    assert result["queue"]["jobs_completed"] == 1
    assert result["queue"]["jobs_failed"] == 1
    assert result["queue"]["jobs_retried"] == 2
    assert result["triggers"]["webhook"] == {"total": 1, "failed": 0}
    assert result["triggers"]["manual"] == {"total": 2, "failed": 1}
    session.close(); engine.dispose()


def test_error_codes_normalize_to_bounded_safe_categories() -> None:
    assert normalise_error_code("AI_PROVIDER_TIMEOUT")[0] == "AI_PROVIDER"
    assert normalise_error_code("AI_OUTPUT_INVALID")[0] == "AI_VALIDATION"
    category, message = normalise_error_code("Authorization: Bearer do-not-store")
    assert category == "WORKFLOW"
    assert "do-not-store" not in message


def test_observability_errors_are_tenant_scoped_and_paginated() -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    session = factory()
    tenant_a, tenant_b = str(uuid4()), str(uuid4())
    session.add_all([Tenant(id=tenant_a, name="A", slug=f"a-{tenant_a[:8]}"), Tenant(id=tenant_b, name="B", slug=f"b-{tenant_b[:8]}")])
    session.flush()
    for index in range(3):
        metadata = {"provider": "OPENAI", "authorization": "secret-token"} if index == 0 else {}
        session.add(ErrorEvent(id=str(uuid4()), tenant_id=tenant_a, error_code="WORKFLOW_FAILED", category="WORKFLOW", severity="ERROR", message="Workflow execution failed safely.", retryable=False, event_metadata=metadata))
    session.add(ErrorEvent(id=str(uuid4()), tenant_id=tenant_b, error_code="OTHER_FAILURE", category="SYSTEM", severity="ERROR", message="System failure.", retryable=False, event_metadata={}))
    session.commit(); session.close()

    def override_db():
        db = factory()
        try: yield db
        finally: db.close()

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).get("/api/v1/observability/errors?limit=2", headers={"X-Tenant-ID": tenant_a})
        assert response.status_code == 200
        assert response.json()["total"] == 3
        assert len(response.json()["items"]) == 2
        assert all(item["error_code"] == "WORKFLOW_FAILED" for item in response.json()["items"])
        assert all("secret-token" not in json.dumps(item) for item in response.json()["items"])
        assert all(set(item["metadata"]).issubset({"provider"}) for item in response.json()["items"])
        assert TestClient(app).get("/api/v1/observability/errors?limit=201", headers={"X-Tenant-ID": tenant_a}).status_code == 422
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()
