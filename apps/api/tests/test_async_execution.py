from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.actions.base import ActionResult
from app.actions.registry import ActionRegistry
from app.database import Base, get_db
from app.main import app
from app.models import ExecutionEvent, ExecutionJob, Tenant, User, Workflow, WorkflowExecution, WorkflowStepExecution, WorkflowVersion
from app.services.execution_events import record_execution_event
from app.services.execution_state import ExecutionStatus, InvalidExecutionTransition, transition_execution
from app.services.execution_submission import ExecutionSubmissionService
from app.services.job_queue import DatabaseJobQueue
from app.worker import ExecutionWorker


class SuccessfulActionInput(BaseModel):
    value: str = "test"


class SuccessfulActionOutput(BaseModel):
    value: str


class SuccessfulTestAction:
    type = "TEST_SUCCESS"
    version = "1"
    input_schema = SuccessfulActionInput
    output_schema = SuccessfulActionOutput

    def execute(self, _context, action_input):
        return ActionResult(success=True, output={"value": action_input.value})


def successful_action_registry_factory(_db):
    return ActionRegistry([SuccessfulTestAction()])


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'async-execution.db'}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def create_published_workflow(session, *, step_type: str = "action", step_config: dict | None = None):
    tenant_id = str(uuid4())
    tenant = Tenant(id=tenant_id, name="Async tenant", slug=f"async-{tenant_id[:8]}", status="ACTIVE")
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
        name="Async workflow",
        description="Database-backed job test",
        status="ACTIVE",
        created_by=user.id,
    )
    version = WorkflowVersion(
        id=str(uuid4()),
        workflow_id=workflow.id,
        version=1,
        definition={
            "trigger": {"type": "webhook"},
            "steps": [{
                "id": "first_step",
                "type": step_type,
                "action_type": "TEST_SUCCESS",
                "config": step_config or {},
            }],
        },
        created_by=user.id,
    )
    session.add_all([tenant, user, workflow, version])
    session.commit()
    workflow.current_version_id = version.id
    session.commit()
    return tenant, workflow, version


def submit_execution(session, *, step_type: str = "action", step_config: dict | None = None):
    tenant, workflow, version = create_published_workflow(session, step_type=step_type, step_config=step_config)
    submitted = ExecutionSubmissionService(session).submit(
        tenant_id=tenant.id,
        workflow_id=workflow.id,
        trigger_type="webhook",
        request_id="req-async-1",
        correlation_id="corr-async-1",
        payload={"hello": "world"},
    )
    return tenant, workflow, version, submitted


def test_execution_state_machine_valid_transitions_and_terminal_protection(session_factory) -> None:
    with session_factory() as session:
        tenant, workflow, _version = create_published_workflow(session)
        execution = ExecutionSubmissionService(session).submit(
            tenant_id=tenant.id,
            workflow_id=workflow.id,
            trigger_type="manual",
        ).execution
        transition_execution(execution, ExecutionStatus.RUNNING)
        transition_execution(execution, ExecutionStatus.SUCCEEDED)

        assert execution.status == "SUCCEEDED"
        assert execution.started_at is not None
        assert execution.completed_at is not None
        with pytest.raises(InvalidExecutionTransition):
            transition_execution(execution, ExecutionStatus.RUNNING)


def test_submission_atomically_persists_queued_execution_job_and_event(session_factory) -> None:
    with session_factory() as session:
        tenant, _workflow, _version, submitted = submit_execution(session)

        assert submitted.execution.status == "QUEUED"
        assert submitted.job.status == "QUEUED"
        assert submitted.job.execution_id == submitted.execution.id
        assert submitted.workflow_version == 1
        event = session.query(ExecutionEvent).filter_by(execution_id=submitted.execution.id).one()
        assert event.event_type == "execution_queued"
        assert event.tenant_id == tenant.id


def test_queue_claim_and_acknowledgement_are_owned_by_worker(session_factory) -> None:
    with session_factory() as session:
        _tenant, _workflow, _version, submitted = submit_execution(session)
        queue = DatabaseJobQueue(session)
        claimed = queue.claim(worker_id="worker-a")

        assert claimed.id == submitted.job.id
        assert claimed.status == "RUNNING"
        assert claimed.attempts == 1
        assert queue.claim(worker_id="worker-b") is None
        with pytest.raises(ValueError, match="JOB_OWNERSHIP_REQUIRED"):
            queue.acknowledge(job_id=claimed.id, worker_id="worker-b", status="SUCCEEDED")

        completed = queue.acknowledge(job_id=claimed.id, worker_id="worker-a", status="SUCCEEDED")
        assert completed.status == "SUCCEEDED"
        assert completed.locked_by is None


def test_job_retry_uses_bounded_backoff_and_max_attempts(session_factory) -> None:
    with session_factory() as session:
        tenant, workflow, _version, submitted = submit_execution(session)
        queue = DatabaseJobQueue(session)
        claimed = queue.claim(worker_id="worker-a")
        assert queue.retry(
            job_id=claimed.id,
            worker_id="worker-a",
            error_code="WORKER_DATABASE_TRANSIENT",
            max_attempts=2,
            base_delay_seconds=0.5,
            max_delay_seconds=2,
        )
        session.refresh(claimed)
        assert claimed.status == "QUEUED"
        assert claimed.available_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)
        claimed.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()

        claimed_again = queue.claim(worker_id="worker-b")
        assert claimed_again.attempts == 2
        execution = session.query(WorkflowExecution).filter_by(id=submitted.execution.id).one()
        transition_execution(execution, ExecutionStatus.RUNNING)
        session.commit()
        assert not queue.retry(
            job_id=claimed_again.id,
            worker_id="worker-b",
            error_code="WORKER_DATABASE_TRANSIENT",
            max_attempts=2,
        )
        session.refresh(claimed_again)
        session.refresh(execution)
        assert claimed_again.status == "FAILED"
        assert execution.status == "FAILED"
        assert execution.workflow_id == workflow.id
        assert tenant.id == execution.tenant_id


def test_stale_running_job_is_requeued_for_recovery(session_factory) -> None:
    with session_factory() as session:
        tenant, _workflow, _version, submitted = submit_execution(session)
        queue = DatabaseJobQueue(session)
        job = queue.claim(worker_id="worker-crashed")
        execution = session.query(WorkflowExecution).filter_by(id=submitted.execution.id).one()
        transition_execution(execution, ExecutionStatus.RUNNING)
        job.locked_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        session.commit()

        assert queue.recover_stale(lease_seconds=30, max_attempts=3) == 1
        session.refresh(job)
        assert job.status == "QUEUED"
        assert job.locked_by is None
        assert job.last_error == "WORKER_LEASE_EXPIRED"
        assert execution.status == "RUNNING"


def test_concurrent_workers_cannot_claim_the_same_job(session_factory) -> None:
    with session_factory() as session:
        _tenant, _workflow, _version, submitted = submit_execution(session)
        job_id = submitted.job.id

    barrier = threading.Barrier(2)
    claimed_ids: list[str] = []
    claim_errors: list[Exception] = []

    def claim(worker_id: str) -> None:
        try:
            with session_factory() as session:
                barrier.wait()
                job = DatabaseJobQueue(session).claim(worker_id=worker_id)
                if job is not None:
                    claimed_ids.append(job.id)
        except Exception as exc:
            claim_errors.append(exc)

    threads = [threading.Thread(target=claim, args=(f"worker-{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not claim_errors
    assert len(claimed_ids) == 1
    assert claimed_ids[0] == job_id


def test_worker_executes_queued_job_to_succeeded_and_records_events(session_factory) -> None:
    with session_factory() as session:
        tenant, workflow, _version, submitted = submit_execution(session)
        execution_id = submitted.execution.id
        job_id = submitted.job.id

    assert ExecutionWorker(
        session_factory,
        worker_id="worker-success",
        action_registry_factory=successful_action_registry_factory,
    ).run_once()

    with session_factory() as session:
        execution = session.query(WorkflowExecution).filter_by(id=execution_id).one()
        job = session.query(ExecutionJob).filter_by(id=job_id).one()
        events = [event.event_type for event in session.query(ExecutionEvent).filter_by(execution_id=execution_id).all()]
        assert execution.status == "SUCCEEDED"
        assert execution.workflow_id == workflow.id
        assert execution.tenant_id == tenant.id
        assert job.status == "SUCCEEDED"
        assert {"execution_claimed", "execution_started", "step_started", "step_completed", "execution_completed"}.issubset(events)
        step = session.query(WorkflowStepExecution).filter_by(execution_id=execution_id, status="COMPLETED").one()
        assert step.duration_ms is not None


def test_worker_records_failed_execution_and_does_not_run_later_steps(session_factory) -> None:
    with session_factory() as session:
        tenant_id = str(uuid4())
        tenant = Tenant(id=tenant_id, name="Async tenant", slug=f"fail-{tenant_id[:8]}", status="ACTIVE")
        user = User(id=str(uuid4()), tenant_id=tenant_id, email=f"owner-{tenant_id[:8]}@example.com", display_name="Owner", role="OWNER", status="ACTIVE")
        workflow = Workflow(id=str(uuid4()), tenant_id=tenant_id, name="Fail workflow", description=None, status="ACTIVE", created_by=user.id)
        version = WorkflowVersion(
            id=str(uuid4()),
            workflow_id=workflow.id,
            version=1,
            definition={
                "trigger": {"type": "manual"},
                "steps": [
                    {"id": "bad_action", "type": "action", "action_type": "UNREGISTERED", "config": {}},
                    {"id": "never", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/never"}},
                ],
            },
            created_by=user.id,
        )
        session.add_all([tenant, user, workflow, version])
        session.commit()
        workflow.current_version_id = version.id
        session.commit()
        submitted = ExecutionSubmissionService(session).submit(tenant_id=tenant.id, workflow_id=workflow.id, trigger_type="manual")
        execution_id = submitted.execution.id
        job_id = submitted.job.id

    assert ExecutionWorker(session_factory, worker_id="worker-failure").run_once()

    with session_factory() as session:
        execution = session.query(WorkflowExecution).filter_by(id=execution_id).one()
        job = session.query(ExecutionJob).filter_by(id=job_id).one()
        assert execution.status == "FAILED"
        assert execution.error_code == "ACTION_TYPE_UNKNOWN"
        assert job.status == "FAILED"
        assert session.query(WorkflowStepExecution).filter_by(execution_id=execution_id).count() == 1


def test_worker_retries_transient_infrastructure_failure(monkeypatch, session_factory) -> None:
    with session_factory() as session:
        _tenant, _workflow, _version, submitted = submit_execution(session)
        execution_id = submitted.execution.id
        job_id = submitted.job.id

    class TransientFailureService:
        def __init__(self, _db, **_kwargs):
            pass

        def execute_execution(self, *_args, **_kwargs):
            raise OperationalError("SELECT 1", {}, Exception("database connection details"))

    monkeypatch.setattr("app.worker.WorkflowExecutionService", TransientFailureService)
    assert ExecutionWorker(
        session_factory,
        worker_id="worker-retry",
        retry_base_delay_seconds=0.1,
    ).run_once()

    with session_factory() as session:
        job = session.query(ExecutionJob).filter_by(id=job_id).one()
        execution = session.query(WorkflowExecution).filter_by(id=execution_id).one()
        assert job.status == "QUEUED"
        assert job.last_error == "WORKER_DATABASE_TRANSIENT"
        assert execution.status == "QUEUED"
        retry_event = session.query(ExecutionEvent).filter_by(execution_id=execution_id, event_type="retry_scheduled").one()
        assert "database connection details" not in str(retry_event.event_metadata)


def test_permanent_worker_exception_fails_execution_before_engine_start(monkeypatch, session_factory) -> None:
    with session_factory() as session:
        _tenant, _workflow, _version, submitted = submit_execution(session)
        execution_id = submitted.execution.id
        job_id = submitted.job.id

    class PermanentWorkerFailure:
        def __init__(self, _db):
            pass

        def execute_execution(self, *_args, **_kwargs):
            raise RuntimeError("unexpected private value")

    monkeypatch.setattr("app.worker.WorkflowExecutionService", PermanentWorkerFailure)
    assert ExecutionWorker(session_factory, worker_id="worker-permanent").run_once()

    with session_factory() as session:
        execution = session.query(WorkflowExecution).filter_by(id=execution_id).one()
        job = session.query(ExecutionJob).filter_by(id=job_id).one()
        assert execution.status == "FAILED"
        assert execution.error_code == "WORKER_EXECUTION_ERROR"
        assert job.status == "FAILED"
        assert job.last_error == "WORKER_EXECUTION_ERROR"
        assert "private value" not in (job.last_error or "")


def test_queued_execution_can_be_cancelled(session_factory) -> None:
    with session_factory() as session:
        tenant, _workflow, _version, submitted = submit_execution(session)
        execution = ExecutionSubmissionService(session).cancel(tenant_id=tenant.id, execution_id=submitted.execution.id)
        job = session.query(ExecutionJob).filter_by(id=submitted.job.id).one()
        assert execution.status == "CANCELLED"
        assert job.status == "CANCELLED"


def test_running_cancellation_is_honored_at_step_boundary(session_factory) -> None:
    with session_factory() as session:
        tenant, _workflow, _version, submitted = submit_execution(session)
        job = DatabaseJobQueue(session).claim(worker_id="worker-cancel")
        execution = session.query(WorkflowExecution).filter_by(id=submitted.execution.id).one()
        transition_execution(execution, ExecutionStatus.RUNNING)
        session.commit()
        requested = ExecutionSubmissionService(session).cancel(tenant_id=tenant.id, execution_id=execution.id)
        assert requested.status == "RUNNING"
        assert requested.cancel_requested_at is not None
        final = __import__("app.services.workflow_execution", fromlist=["WorkflowExecutionService"]).WorkflowExecutionService(
            session,
            action_registry=successful_action_registry_factory(session),
        ).execute_execution(
            execution.id,
            tenant.id,
            success_status="SUCCEEDED",
            job_id=job.id,
            worker_id="worker-cancel",
        )
        assert final.status == "CANCELLED"


def test_tenant_cannot_cancel_another_tenants_execution(session_factory) -> None:
    with session_factory() as session:
        tenant, _workflow, _version, submitted = submit_execution(session)
        with pytest.raises(PermissionError, match="TENANT_SCOPE_VIOLATION"):
            ExecutionSubmissionService(session).cancel(tenant_id="another-tenant", execution_id=submitted.execution.id)
        assert tenant.id != "another-tenant"


def test_event_metadata_and_worker_logs_do_not_include_secrets(session_factory, caplog) -> None:
    with session_factory() as session:
        tenant, workflow, _version, submitted = submit_execution(session)
        execution = session.query(WorkflowExecution).filter_by(id=submitted.execution.id).one()
        with caplog.at_level(logging.INFO, logger="atlasops.execution"):
            event = record_execution_event(
                session,
                execution,
                "step_failed",
                metadata={"error_code": "Bearer secret-value", "status": "RUNNING", "authorization": "secret-value"},
                commit=True,
            )
        assert "authorization" not in event.event_metadata
        assert "secret-value" not in str(event.event_metadata)
        assert "secret-value" not in caplog.text
        assert workflow.id == execution.workflow_id
        assert tenant.id == execution.tenant_id


def test_api_webhook_and_manual_execution_only_enqueue(session_factory) -> None:
    with session_factory() as setup_session:
        tenant, workflow, _version = create_published_workflow(setup_session)
        tenant_id = tenant.id
        workflow_id = workflow.id

    def override_get_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        webhook_response = client.post(
            f"/api/v1/webhooks/{workflow_id}",
            json={"source": "test"},
            headers={"X-Tenant-ID": tenant_id, "Idempotency-Key": "async-event-1"},
        )
        assert webhook_response.status_code == 202
        webhook_execution_id = webhook_response.json()["execution_id"]
        assert webhook_response.json()["status"] == "QUEUED"
        assert "job_id" not in webhook_response.json()
        assert "worker_id" not in webhook_response.json()

        manual_response = client.post(
            f"/api/v1/workflows/{workflow_id}/execute",
            json={"trigger_type": "manual", "payload": {"source": "manual"}},
            headers={"X-Tenant-ID": tenant_id},
        )
        assert manual_response.status_code == 202
        manual_execution_id = manual_response.json()["execution_id"]
        assert manual_response.json()["status"] == "QUEUED"

        with session_factory() as session:
            assert session.query(ExecutionJob).filter_by(execution_id=webhook_execution_id, status="QUEUED").count() == 1
            assert session.query(ExecutionJob).filter_by(execution_id=manual_execution_id, status="QUEUED").count() == 1
            assert session.query(WorkflowStepExecution).filter(WorkflowStepExecution.execution_id.in_([webhook_execution_id, manual_execution_id])).count() == 0
    finally:
        app.dependency_overrides.clear()


def test_api_cancel_is_tenant_scoped_and_updates_queued_job(session_factory) -> None:
    with session_factory() as setup_session:
        tenant, workflow, _version = create_published_workflow(setup_session)
        submitted = ExecutionSubmissionService(setup_session).submit(
            tenant_id=tenant.id,
            workflow_id=workflow.id,
            trigger_type="manual",
        )
        tenant_id = tenant.id
        execution_id = submitted.execution.id
        job_id = submitted.job.id

    def override_get_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        forbidden = client.post(
            f"/api/v1/executions/{execution_id}/cancel",
            headers={"X-Tenant-ID": "other-tenant"},
        )
        assert forbidden.status_code == 404
        missing = client.post(
            f"/api/v1/executions/{uuid4()}/cancel",
            headers={"X-Tenant-ID": "other-tenant"},
        )
        assert missing.status_code == 404
        assert forbidden.json()["error"]["code"] == missing.json()["error"]["code"]

        cancelled = client.post(
            f"/api/v1/executions/{execution_id}/cancel",
            headers={"X-Tenant-ID": tenant_id},
        )
        assert cancelled.status_code == 202
        assert cancelled.json()["status"] == "CANCELLED"
        with session_factory() as session:
            assert session.query(ExecutionJob).filter_by(id=job_id).one().status == "CANCELLED"
    finally:
        app.dependency_overrides.clear()


def test_worker_requeues_retryable_action_failure_but_not_permanent_failure(monkeypatch, session_factory) -> None:
    with session_factory() as session:
        _tenant, _workflow, _version, submitted = submit_execution(session)
        execution_id = submitted.execution.id
        job_id = submitted.job.id

    class RetryableActionService:
        def __init__(self, db, **_kwargs):
            self.db = db

        def execute_execution(self, execution_id, tenant_id, **_kwargs):
            execution = self.db.query(WorkflowExecution).filter_by(id=execution_id, tenant_id=tenant_id).one()
            transition_execution(execution, ExecutionStatus.RUNNING)
            execution.error_code = "HTTP_RESPONSE_ERROR"
            self.db.add(
                WorkflowStepExecution(
                    id=str(uuid4()),
                    execution_id=execution.id,
                    step_id="first_step",
                    step_type="HTTP_REQUEST",
                    action_type="HTTP_REQUEST",
                    status="FAILED",
                    action_metadata={"retryable": True},
                    started_at=datetime.now(timezone.utc),
                )
            )
            self.db.commit()
            return execution

    monkeypatch.setattr("app.worker.WorkflowExecutionService", RetryableActionService)
    # Keep the retry unavailable while the permanent-failure job is submitted;
    # otherwise a slow full-suite run may make the first retry due first.
    worker = ExecutionWorker(session_factory, worker_id="worker-action-retry", retry_base_delay_seconds=30)
    assert worker.run_once()
    with session_factory() as session:
        assert session.query(ExecutionJob).filter_by(id=job_id).one().status == "QUEUED"
        assert session.query(WorkflowExecution).filter_by(id=execution_id).one().status == "RUNNING"

    with session_factory() as session:
        _tenant, _workflow, _version, submitted = submit_execution(session)
        permanent_execution_id = submitted.execution.id
        permanent_job_id = submitted.job.id

    class PermanentActionService(RetryableActionService):
        def execute_execution(self, execution_id, tenant_id, **kwargs):
            execution = super().execute_execution(execution_id, tenant_id, **kwargs)
            transition_execution(execution, ExecutionStatus.FAILED)
            execution.error_code = "HTTP_RESPONSE_ERROR"
            self.db.commit()
            return execution

    monkeypatch.setattr("app.worker.WorkflowExecutionService", PermanentActionService)
    assert worker.run_once()
    with session_factory() as session:
        assert session.query(ExecutionJob).filter_by(id=permanent_job_id).one().status == "FAILED"
        assert session.query(WorkflowExecution).filter_by(id=permanent_execution_id).one().status == "FAILED"
