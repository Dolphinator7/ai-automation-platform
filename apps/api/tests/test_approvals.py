from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pydantic import BaseModel
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.actions.base import ActionResult
from app.actions.http_request import HttpRequestInput
from app.actions.registry import ActionRegistry
from app.database import Base
from app.api.routes.approvals import resolve as resolve_approval_route
from app.models import Approval, AuditEvent, ExecutionJob, Membership, Tenant, User, Workflow, WorkflowExecution, WorkflowStepExecution, WorkflowVersion
from app.services.approval_service import ApprovalService
from app.services.execution_state import ExecutionStatus
from app.services.execution_submission import ExecutionSubmissionService
from app.services.job_queue import DatabaseJobQueue
from app.services.workflow_execution import WorkflowExecutionService


class Input(BaseModel):
    channel: str
    message: str


class ProtectedAction:
    type = "SLACK_SEND_MESSAGE"
    input_schema = Input
    calls = 0

    def safe_input_summary(self, value):
        return {"channel": value.channel, "message_preview": value.message[:100]}

    def execute(self, _context, _input):
        type(self).calls += 1
        return ActionResult(success=True, output={"sent": True})


class HttpInput(BaseModel):
    url: str


class ProtectedHttpAction(ProtectedAction):
    type = "HTTP_REQUEST"
    input_schema = HttpRequestInput

    def safe_input_summary(self, value):
        return {"action_type": "HTTP_REQUEST", "url_origin": value.url.split('/')[0] + "//" + value.url.split('/')[2]}


def setup(action_type="SLACK_SEND_MESSAGE", config=None):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    tenant_id = str(uuid4())
    user = User(id=str(uuid4()), tenant_id=tenant_id, email=f"{uuid4()}@example.test", display_name="Workflow creator", role="OWNER", status="ACTIVE")
    tenant = Tenant(id=tenant_id, name="Test", slug=str(uuid4()))
    membership = Membership(id=str(uuid4()), user_id=user.id, tenant_id=tenant_id, role="OWNER", status="ACTIVE")
    workflow = Workflow(id=str(uuid4()), tenant_id=tenant_id, name="Gated", status="ACTIVE", created_by=user.id)
    config = config or ({"channel": "#ops", "message": "Reviewable text"} if action_type == "SLACK_SEND_MESSAGE" else {"url": "https://api.example.test/send"})
    definition = {"trigger": {"type": "webhook"}, "steps": [{"id": "send", "type": "action", "action_type": action_type, "config": config, "approval": {"requires_approval": True, "risk_level": "HIGH"}}]}
    version = WorkflowVersion(id=str(uuid4()), workflow_id=workflow.id, version=1, status="PUBLISHED", definition=definition, created_by=user.id)
    db.add_all([tenant, user, membership, workflow, version]); db.flush()
    workflow.published_version_id = version.id
    execution = WorkflowExecution(id=str(uuid4()), tenant_id=tenant_id, workflow_id=workflow.id, workflow_version_id=version.id, status="QUEUED", trigger_type="webhook", correlation_id=str(uuid4()), payload={})
    db.add(execution); db.flush()
    job = DatabaseJobQueue(db).enqueue(tenant_id=tenant_id, execution_id=execution.id)
    db.commit()
    return engine, db, tenant_id, user, workflow, version, execution, job


def add_approver(db, tenant_id):
    user = User(
        id=str(uuid4()),
        tenant_id=tenant_id,
        email=f"{uuid4()}@example.test",
        display_name="Independent approver",
        role="OPERATOR",
        status="ACTIVE",
    )
    membership = Membership(
        id=str(uuid4()),
        user_id=user.id,
        tenant_id=tenant_id,
        role="OPERATOR",
        status="ACTIVE",
    )
    db.add_all([user, membership])
    db.commit()
    return user


def test_approval_pauses_then_resumes_protected_action_once():
    engine, db, tenant_id, user, workflow, version, execution, job = setup()
    ProtectedAction.calls = 0
    action = ProtectedAction()
    action.calls = 0
    registry = ActionRegistry([action])
    claimed = DatabaseJobQueue(db).claim(worker_id="worker", lease_seconds=60)
    assert claimed
    paused = WorkflowExecutionService(db, action_registry=registry).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker")
    approval = db.query(Approval).one()
    assert paused.status == "WAITING_FOR_APPROVAL"
    assert db.query(ExecutionJob).one().status == "WAITING_FOR_APPROVAL"
    assert db.query(WorkflowStepExecution).one().status == "WAITING_FOR_APPROVAL"
    assert ProtectedAction.calls == 0
    assert approval.status == "PENDING"
    with pytest.raises(PermissionError, match="REQUESTER_CANNOT_APPROVE"):
        ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=user.id, outcome="APPROVED")
    with pytest.raises(HTTPException) as route_error:
        resolve_approval_route(db, tenant_id, approval.id, user.id, "APPROVED", None)
    assert route_error.value.status_code == 403
    assert route_error.value.detail == {
        "code": "REQUESTER_CANNOT_APPROVE",
        "message": "The requester cannot approve or reject their own action.",
    }
    approver = add_approver(db, tenant_id)
    ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=approver.id, outcome="APPROVED")
    assert db.query(WorkflowExecution).one().status == "QUEUED"
    assert db.query(ExecutionJob).one().status == "QUEUED"
    DatabaseJobQueue(db).claim(worker_id="worker-2", lease_seconds=60)
    result = WorkflowExecutionService(db, action_registry=registry).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker-2", success_status="SUCCEEDED")
    assert result.status == "SUCCEEDED"
    assert ProtectedAction.calls == 1
    assert db.query(Approval).one().status == "APPROVED"
    assert {event.event_type for event in db.query(AuditEvent).all()} >= {"approval_requested", "approval_approved"}
    db.close(); engine.dispose()


def test_reject_and_expiry_cannot_execute_action():
    engine, db, tenant_id, user, workflow, version, execution, job = setup()
    ProtectedAction.calls = 0
    action = ProtectedAction(); action.calls = 0
    registry = ActionRegistry([action])
    DatabaseJobQueue(db).claim(worker_id="worker", lease_seconds=60)
    WorkflowExecutionService(db, action_registry=registry).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker")
    approval = db.query(Approval).one()
    approver = add_approver(db, tenant_id)
    ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=approver.id, outcome="REJECTED", reason="Not appropriate")
    assert db.query(WorkflowExecution).one().status == "FAILED"
    assert ProtectedAction.calls == 0
    # A resolved approval cannot be approved or otherwise reused.
    try:
        ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=approver.id, outcome="APPROVED")
        assert False, "resolved approval was accepted"
    except ValueError as exc:
        assert str(exc) == "APPROVAL_NOT_PENDING"
    db.close(); engine.dispose()


def test_expiry_and_tenant_scope_fail_closed():
    engine, db, tenant_id, user, workflow, version, execution, job = setup()
    DatabaseJobQueue(db).claim(worker_id="worker", lease_seconds=60)
    WorkflowExecutionService(db, action_registry=ActionRegistry([ProtectedAction()])).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker")
    approval = db.query(Approval).one()
    approval.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1); db.commit()
    try:
        ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=user.id, outcome="APPROVED")
        assert False, "expired approval was accepted"
    except ValueError as exc:
        assert str(exc) == "APPROVAL_EXPIRED"
    assert db.query(Approval).one().status == "EXPIRED"
    try:
        ApprovalService(db).resolve(approval_id=approval.id, tenant_id="other-tenant", actor_id=user.id, outcome="APPROVED")
        assert False, "cross-tenant access was accepted"
    except PermissionError as exc:
        assert str(exc) == "TENANT_SCOPE_VIOLATION"
    db.close(); engine.dispose()


def test_protected_http_action_does_not_run_before_human_approval():
    engine, db, tenant_id, user, workflow, version, execution, job = setup("HTTP_REQUEST")
    ProtectedHttpAction.calls = 0
    action = ProtectedHttpAction(); action.calls = 0
    DatabaseJobQueue(db).claim(worker_id="worker", lease_seconds=60)
    WorkflowExecutionService(db, action_registry=ActionRegistry([action])).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker")
    assert ProtectedHttpAction.calls == 0
    approval = db.query(Approval).one()
    assert approval.action_summary["url_origin"] == "https://api.example.test"
    approver = add_approver(db, tenant_id)
    ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=approver.id, outcome="APPROVED")
    DatabaseJobQueue(db).claim(worker_id="worker-2", lease_seconds=60)
    WorkflowExecutionService(db, action_registry=ActionRegistry([action])).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker-2")
    assert ProtectedHttpAction.calls == 1
    db.close(); engine.dispose()


def test_cancelled_approval_cannot_be_resolved_and_duplicate_request_is_idempotent():
    engine, db, tenant_id, user, workflow, version, execution, job = setup()
    ProtectedAction.calls = 0
    action = ProtectedAction()
    DatabaseJobQueue(db).claim(worker_id="worker", lease_seconds=60)
    WorkflowExecutionService(db, action_registry=ActionRegistry([action])).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker")
    approval = db.query(Approval).one()
    step = db.query(WorkflowStepExecution).one()
    duplicate = ApprovalService(db).request(execution=execution, step=step, action_type="SLACK_SEND_MESSAGE", risk_level="HIGH", summary={}, reason="retry")
    assert duplicate.id == approval.id
    ExecutionSubmissionService(db).cancel(tenant_id=tenant_id, execution_id=execution.id)
    assert db.query(Approval).one().status == "CANCELLED"
    assert db.query(WorkflowExecution).one().status == "CANCELLED"
    try:
        ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=user.id, outcome="APPROVED")
        assert False, "cancelled approval was accepted"
    except ValueError as exc:
        assert str(exc) == "APPROVAL_NOT_PENDING"
    assert ProtectedAction.calls == 0
    db.close(); engine.dispose()


def test_ineligible_user_cannot_approve():
    engine, db, tenant_id, user, workflow, version, execution, job = setup()
    action = ProtectedAction()
    DatabaseJobQueue(db).claim(worker_id="worker", lease_seconds=60)
    WorkflowExecutionService(db, action_registry=ActionRegistry([action])).execute_execution(execution.id, tenant_id, job_id=job.id, worker_id="worker")
    approval = db.query(Approval).one()
    viewer = User(id=str(uuid4()), tenant_id=tenant_id, email=f"{uuid4()}@example.test", display_name="Viewer", role="VIEWER", status="ACTIVE")
    viewer_membership = Membership(id=str(uuid4()), user_id=viewer.id, tenant_id=tenant_id, role="VIEWER", status="ACTIVE")
    db.add_all([viewer, viewer_membership]); db.commit()
    try:
        ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=viewer.id, outcome="APPROVED")
        assert False, "viewer approved action"
    except PermissionError as exc:
        assert str(exc) == "APPROVER_REQUIRED"
    assert db.query(Approval).one().status == "PENDING"

    other_tenant = Tenant(id=str(uuid4()), name="Other", slug=f"other-{uuid4().hex[:8]}")
    other_user = User(
        id=str(uuid4()),
        tenant_id=other_tenant.id,
        email=f"{uuid4()}@example.test",
        display_name="Other tenant owner",
        role="OWNER",
        status="ACTIVE",
    )
    other_membership = Membership(
        id=str(uuid4()),
        user_id=other_user.id,
        tenant_id=other_tenant.id,
        role="OWNER",
        status="ACTIVE",
    )
    db.add_all([other_tenant, other_user, other_membership])
    db.commit()
    try:
        ApprovalService(db).resolve(approval_id=approval.id, tenant_id=tenant_id, actor_id=other_user.id, outcome="APPROVED")
        assert False, "cross-tenant member approved action"
    except PermissionError as exc:
        assert str(exc) == "APPROVER_REQUIRED"
    assert db.query(Approval).one().status == "PENDING"
    db.close(); engine.dispose()
