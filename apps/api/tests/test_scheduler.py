from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import ExecutionJob, Tenant, User, Workflow, WorkflowExecution, WorkflowStepExecution, WorkflowVersion
from app.services.workflow_service import WorkflowService
from app.triggers.schedule import ScheduleConfig, current_occurrence
from app.triggers.scheduler import ScheduleDispatcher


@pytest.fixture
def schedule_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'schedules.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = factory()
    try:
        yield db, factory
    finally:
        db.close()
        engine.dispose()


def create_scheduled_workflow(db, *, status="PUBLISHED", frequency="interval"):
    tenant = Tenant(id=str(uuid4()), name="Scheduled tenant", slug=f"schedule-{uuid4().hex[:8]}", status="ACTIVE")
    user = User(id=str(uuid4()), tenant_id=tenant.id, email=f"{uuid4().hex}@schedule.example", display_name="Scheduler", role="OWNER", status="ACTIVE")
    db.add_all([tenant, user])
    db.commit()
    trigger = {"type": "schedule", "frequency": "interval", "interval_minutes": 15} if frequency == "interval" else {"type": "schedule", "frequency": "daily", "at": "09:00", "timezone": "Africa/Lagos"}
    workflow = WorkflowService(db).create_workflow(
        tenant_id=tenant.id,
        name="Scheduled report",
        description=None,
        created_by=user.id,
        definition={"trigger": trigger, "steps": [{"id": "format", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/report"}}]},
    )
    if status == "PUBLISHED":
        WorkflowService(db).publish_workflow(tenant.id, workflow.id)
    elif status == "ARCHIVED":
        WorkflowService(db).archive_workflow(tenant.id, workflow.id)
    return tenant, workflow


def test_schedule_dispatcher_enqueues_durable_execution_once_and_never_runs_steps(schedule_db) -> None:
    db, factory = schedule_db
    tenant, workflow = create_scheduled_workflow(db)
    dispatcher = ScheduleDispatcher(factory)
    now = datetime(2026, 10, 4, 9, 0, tzinfo=timezone.utc)

    assert dispatcher.run_once(now) == 1
    assert dispatcher.run_once(now) == 0
    execution = db.query(WorkflowExecution).filter_by(workflow_id=workflow.id, tenant_id=tenant.id).one()
    job = db.query(ExecutionJob).filter_by(execution_id=execution.id).one()
    assert execution.status == "QUEUED"
    assert execution.trigger_type == "schedule"
    assert execution.workflow_version_id == workflow.published_version_id
    assert job.status == "QUEUED"
    assert db.query(WorkflowStepExecution).filter_by(execution_id=execution.id).count() == 0


def test_schedule_dispatcher_skips_archived_and_inactive_tenant_workflows(schedule_db) -> None:
    db, factory = schedule_db
    archived_tenant, archived = create_scheduled_workflow(db, status="PUBLISHED")
    WorkflowService(db).archive_workflow(archived_tenant.id, archived.id)
    inactive_tenant, _inactive_workflow = create_scheduled_workflow(db, status="PUBLISHED")
    inactive_tenant.status = "DISABLED"
    db.commit()
    assert ScheduleDispatcher(factory).run_once(datetime(2026, 10, 4, 9, 0, tzinfo=timezone.utc)) == 0
    assert db.query(WorkflowExecution).count() == 0


def test_schedule_occurrence_supports_daily_timezone_and_schedule_validation() -> None:
    schedule = ScheduleConfig(frequency="daily", at="09:00", timezone="Africa/Lagos")
    current = datetime(2026, 10, 4, 8, 5, tzinfo=timezone.utc)
    assert current_occurrence(schedule, current) == datetime(2026, 10, 4, 8, 0, tzinfo=timezone.utc)
    with pytest.raises(ValidationError):
        ScheduleConfig(frequency="daily", at="25:00", timezone="UTC")
    with pytest.raises(ValidationError):
        ScheduleConfig(frequency="weekly", at="09:00", timezone="Unknown/Zone")


def test_schedule_dispatcher_only_enqueues_inside_due_window(schedule_db) -> None:
    db, factory = schedule_db
    create_scheduled_workflow(db)
    dispatcher = ScheduleDispatcher(factory, max_lateness_seconds=30)
    assert dispatcher.run_once(datetime(2026, 10, 4, 9, 4, tzinfo=timezone.utc)) == 0


def test_schedule_dispatcher_pages_past_older_workflows(schedule_db) -> None:
    db, factory = schedule_db
    _, older_workflow = create_scheduled_workflow(db)
    _, scheduled_workflow = create_scheduled_workflow(db)
    older_workflow.updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    older_version = db.query(WorkflowVersion).filter_by(id=older_workflow.published_version_id).one()
    older_version.definition = {"trigger": {"type": "manual"}, "steps": []}
    db.commit()

    now = datetime(2026, 10, 4, 9, 0, tzinfo=timezone.utc)
    assert ScheduleDispatcher(factory).run_once(now, limit=1) == 1
    execution = db.query(WorkflowExecution).one()
    assert execution.workflow_id == scheduled_workflow.id
