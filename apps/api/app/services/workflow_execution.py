from __future__ import annotations

import re
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.orm import Session
from pydantic import ValidationError

from app.actions.base import ActionContext, ActionError, ActionResult
from app.actions.defaults import create_default_action_registry
from app.actions.credentials import CredentialProvider
from app.actions.http_request import safe_action_input_summary
from app.actions.registry import ActionRegistry, UnknownActionError
from app.actions.variables import VariableResolutionError, resolve_variables
from app.models import Workflow, WorkflowExecution, WorkflowStepExecution, WorkflowVersion
from app.services.execution_events import log_execution_event, record_execution_event
from app.services.execution_state import ExecutionStatus, LEGACY_COMPLETED_STATUS, is_terminal_execution_status, transition_execution
from app.workflow_validation import WorkflowValidationError, validate_workflow_definition


def elapsed_milliseconds(started_at: datetime | None, completed_at: datetime) -> int | None:
    if started_at is None:
        return None
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    if completed_at.tzinfo is None:
        completed_at = completed_at.replace(tzinfo=timezone.utc)
    return max(0, int((completed_at - started_at).total_seconds() * 1000))


class WorkflowExecutionService:
    def __init__(
        self,
        db: Session,
        max_attempts: int = 3,
        action_registry: ActionRegistry | None = None,
        credential_provider: CredentialProvider | None = None,
        ai_service=None,
    ):
        self.db = db
        self.max_attempts = max_attempts
        if action_registry is None:
            from app.services.integration_service import IntegrationService

            integrations = IntegrationService(db)
            action_registry = create_default_action_registry(
                credential_provider,
                connection_provider=integrations,
                integration_registry=integrations.registry,
                ai_service=ai_service,
            )
        self.action_registry = action_registry

    def _workflow_for_execution(self, tenant_id: str, workflow_id: str) -> Workflow:
        workflow = self.db.query(Workflow).filter_by(id=workflow_id).one_or_none()
        if workflow is None:
            raise ValueError("WORKFLOW_NOT_FOUND")
        if workflow.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return workflow

    def get_execution_for_tenant(self, tenant_id: str, execution_id: str) -> WorkflowExecution:
        execution = self.db.query(WorkflowExecution).filter_by(id=execution_id).one_or_none()
        if execution is None:
            raise ValueError("EXECUTION_NOT_FOUND")
        if execution.tenant_id != tenant_id:
            raise PermissionError("TENANT_SCOPE_VIOLATION")
        return execution

    def get_execution_by_idempotency_key(
        self,
        *,
        tenant_id: str,
        workflow_id: str,
        idempotency_key: str,
    ) -> WorkflowExecution | None:
        return (
            self.db.query(WorkflowExecution)
            .filter_by(tenant_id=tenant_id, workflow_id=workflow_id, idempotency_key=idempotency_key)
            .order_by(WorkflowExecution.created_at.desc())
            .first()
        )

    def enqueue_execution(
        self,
        tenant_id: str,
        workflow_id: str,
        trigger_type: str,
        idempotency_key: str | None = None,
        created_by: str | None = None,
        correlation_id: str | None = None,
        payload: dict | list | None = None,
        request_id: str | None = None,
        workflow_version_id: str | None = None,
        commit: bool = True,
    ) -> WorkflowExecution:
        workflow = self._workflow_for_execution(tenant_id, workflow_id)
        if workflow.status not in {"PUBLISHED", "ACTIVE"}:
            raise ValueError("WORKFLOW_INACTIVE")

        normalized_idempotency_key = idempotency_key.strip() if isinstance(idempotency_key, str) else None
        if normalized_idempotency_key:
            existing = self.get_execution_by_idempotency_key(
                tenant_id=tenant_id,
                workflow_id=workflow_id,
                idempotency_key=normalized_idempotency_key,
            )
            if existing is not None:
                raise ValueError("IDEMPOTENCY_CONFLICT")

        default_version_id = workflow.published_version_id if workflow.status == "PUBLISHED" else workflow.current_version_id
        selected_version_id = workflow_version_id or default_version_id
        if workflow.status == "PUBLISHED" and selected_version_id != workflow.published_version_id:
            raise ValueError("WORKFLOW_VERSION_NOT_PUBLISHED")
        if selected_version_id is None:
            raise ValueError("WORKFLOW_VERSION_UNAVAILABLE")
        version = self.db.query(WorkflowVersion).filter_by(id=selected_version_id, workflow_id=workflow_id).one_or_none()
        if version is None:
            raise ValueError("WORKFLOW_VERSION_UNAVAILABLE")
        if workflow.status == "PUBLISHED" and version.status != "PUBLISHED":
            raise ValueError("WORKFLOW_VERSION_NOT_PUBLISHED")

        execution = WorkflowExecution(
            id=str(uuid4()),
            tenant_id=tenant_id,
            workflow_id=workflow_id,
            workflow_version_id=selected_version_id,
            status="QUEUED",
            trigger_type=trigger_type,
            idempotency_key=normalized_idempotency_key,
            correlation_id=(correlation_id or str(uuid4())).strip() or str(uuid4()),
            request_id=request_id[:255] if request_id and re.fullmatch(r"[A-Za-z0-9_.:-]{1,255}", request_id) else None,
            payload=payload or {},
            retry_count=0,
            created_at=datetime.now(timezone.utc),
        )
        self.db.add(execution)
        if commit:
            record_execution_event(
                self.db,
                execution,
                "execution_queued",
                metadata={"request_id": request_id, "status": ExecutionStatus.QUEUED.value},
            )
            self.db.commit()
            self.db.refresh(execution)
        return execution

    def execute_execution(
        self,
        execution_id: str,
        tenant_id: str,
        *,
        success_status: str = LEGACY_COMPLETED_STATUS,
        job_id: str | None = None,
        worker_id: str | None = None,
        defer_retryable_action_failures: bool = False,
    ) -> WorkflowExecution:
        execution = self.get_execution_for_tenant(tenant_id, execution_id)
        if is_terminal_execution_status(execution.status):
            raise ValueError("INVALID_STATE_TRANSITION")

        workflow_version = (
            self.db.query(WorkflowVersion)
            .filter_by(id=execution.workflow_version_id)
            .one_or_none()
        )
        if workflow_version is None:
            raise ValueError("WORKFLOW_VERSION_NOT_FOUND")

        try:
            validate_workflow_definition(workflow_version.definition, validate_actions=False)
            validation_errors = []
        except WorkflowValidationError as exc:
            validation_errors = exc.errors
        if validation_errors:
            first_error = validation_errors[0]
            transition_execution(execution, ExecutionStatus.FAILED)
            execution.error_code = first_error["code"]
            execution.error_message = first_error["message"]
            record_execution_event(
                self.db,
                execution,
                "execution_failed",
                job_id=job_id,
                metadata={"worker_id": worker_id, "error_code": execution.error_code},
            )
            self.db.commit()
            return execution

        if execution.status == ExecutionStatus.QUEUED.value:
            transition_execution(execution, ExecutionStatus.RUNNING)
        elif execution.status != ExecutionStatus.RUNNING.value:
            raise ValueError("INVALID_STATE_TRANSITION")
        execution.error_code = None
        execution.error_message = None
        self.db.commit()
        record_execution_event(
            self.db,
            execution,
            "execution_started",
            job_id=job_id,
            metadata={"request_id": execution.request_id, "worker_id": worker_id, "status": execution.status},
            commit=True,
        )

        steps = workflow_version.definition.get("steps", [])
        workflow = self.db.query(Workflow).filter_by(id=execution.workflow_id).one()
        prior_steps = (
            self.db.query(WorkflowStepExecution)
            .filter_by(execution_id=execution.id, status="COMPLETED")
            .order_by(WorkflowStepExecution.completed_at.asc())
            .all()
        )
        completed_steps = {item.step_id: item for item in prior_steps}
        latest_steps = {
            item.step_id: item
            for item in self.db.query(WorkflowStepExecution)
            .filter_by(execution_id=execution.id)
            .order_by(WorkflowStepExecution.started_at.asc())
            .all()
        }
        step_outputs: dict[str, dict] = {item.step_id: item.output or {} for item in prior_steps}
        for step in steps:
            self.db.refresh(execution, attribute_names=["status", "cancel_requested_at"])
            if execution.cancel_requested_at is not None:
                transition_execution(execution, ExecutionStatus.CANCELLED)
                record_execution_event(
                    self.db,
                    execution,
                    "execution_cancelled",
                    job_id=job_id,
                    metadata={"worker_id": worker_id, "reason_code": "CANCEL_REQUESTED"},
                )
                self.db.commit()
                return execution

            step_type = step["type"]
            configured_action_type = step.get("action_type") or step.get("config", {}).get("action_type")
            if step_type.lower() == "action":
                action_type = configured_action_type or ""
            elif self.action_registry.contains(step_type):
                action_type = step_type
            else:
                action_type = None

            if step["id"] in completed_steps:
                continue
            step_execution = latest_steps.get(step["id"])
            if step_execution is None:
                step_execution = WorkflowStepExecution(
                    id=str(uuid4()),
                    execution_id=execution.id,
                    step_id=step["id"],
                    step_type=step_type,
                    action_type=action_type.upper() if isinstance(action_type, str) else None,
                    status="RUNNING",
                    attempt=1,
                    started_at=datetime.now(timezone.utc),
                    input={"config": step.get("config", {})} if action_type is None else None,
                )
                self.db.add(step_execution)
            else:
                step_execution.status = "RUNNING"
                step_execution.attempt += 1
                step_execution.started_at = datetime.now(timezone.utc)
                step_execution.completed_at = None
                step_execution.duration_ms = None
                step_execution.error_code = None
                step_execution.error_message = None
            self.db.flush()
            record_execution_event(
                self.db,
                execution,
                "step_started",
                job_id=job_id,
                metadata={"worker_id": worker_id, "step_id": step["id"], "action_type": action_type, "attempt": step_execution.attempt},
            )
            self.db.commit()

            log_execution_event(
                "step_started",
                request_id=execution.request_id,
                execution_id=execution.id,
                workflow_id=execution.workflow_id,
                tenant_id=tenant_id,
                correlation_id=execution.correlation_id,
                job_id=job_id,
                worker_id=worker_id,
                step_id=step["id"],
                action_type=action_type,
                attempt=step_execution.attempt,
            )

            if action_type is not None:
                action_result: ActionResult
                try:
                    action = self.action_registry.resolve(action_type)
                    action_config = dict(step.get("config", {}))
                    action_config.pop("action_type", None)
                    context = ActionContext(
                        tenant_id=tenant_id,
                        execution_id=execution.id,
                        workflow_id=execution.workflow_id,
                        workflow_version_id=workflow_version.id,
                        node_id=step["id"],
                        correlation_id=execution.correlation_id,
                        trigger=execution.payload or {},
                        step_outputs=step_outputs,
                        workflow={
                            "id": workflow.id,
                            "name": workflow.name,
                            "version": workflow_version.version,
                        },
                    )
                    resolved_config = resolve_variables(action_config, context)
                    parsed_input = action.input_schema.model_validate(resolved_config)
                    if action.type == "HTTP_REQUEST":
                        step_execution.input = {"config": safe_action_input_summary(parsed_input)}
                    elif callable(getattr(action, "safe_input_summary", None)):
                        step_execution.input = {"config": action.safe_input_summary(parsed_input)}
                    else:
                        step_execution.input = {"config": {"action_type": action.type}}
                except UnknownActionError:
                    action_result = ActionResult(
                        success=False,
                        error=ActionError("ACTION_TYPE_UNKNOWN", "The configured action type is not registered."),
                        metadata={"action_type": str(action_type).upper()},
                    )
                except VariableResolutionError as exc:
                    action_result = ActionResult(
                        success=False,
                        error=ActionError(str(exc), "The action contains an unsupported or unresolved workflow variable."),
                        metadata={"action_type": str(action_type).upper()},
                    )
                except ValidationError:
                    input_error_code = "AI_INPUT_INVALID" if str(action_type).upper() in {"AI_CLASSIFY", "AI_EXTRACT"} else "ACTION_INPUT_INVALID"
                    action_result = ActionResult(
                        success=False,
                        error=ActionError(input_error_code, "The action input is invalid."),
                        metadata={"action_type": str(action_type).upper()},
                    )
                except Exception:
                    action_result = ActionResult(
                        success=False,
                        error=ActionError("ACTION_INPUT_INVALID", "The action input is invalid."),
                        metadata={"action_type": str(action_type).upper()},
                    )
                else:
                    approval_policy = step.get("approval") or {}
                    if approval_policy.get("requires_approval") is True:
                        from app.models import Approval
                        from app.services.approval_service import ApprovalService

                        prior_approval = self.db.query(Approval).filter_by(step_execution_id=step_execution.id).one_or_none()
                        if prior_approval is None:
                            ApprovalService(self.db).request(
                                execution=execution,
                                step=step_execution,
                                action_type=action.type,
                                risk_level=approval_policy.get("risk_level", "MEDIUM"),
                                summary=(step_execution.input or {}).get("config", {"action_type": action.type}),
                                reason=approval_policy.get("reason", "This action requires human review under workflow configuration."),
                                requested_by=workflow.created_by,
                                expires_minutes=approval_policy.get("expires_minutes", 1440),
                                job_id=job_id,
                                worker_id=worker_id,
                            )
                            return execution
                        if prior_approval.status != "APPROVED":
                            self.db.rollback()
                            return execution
                    try:
                        action_result = action.execute(context, parsed_input)
                    except Exception:
                        action_result = ActionResult(
                            success=False,
                            error=ActionError("ACTION_EXECUTION_FAILED", "The action failed safely."),
                            metadata={"action_type": str(action_type).upper()},
                        )

                step_execution.status = "COMPLETED" if action_result.success else "FAILED"
                step_execution.output = action_result.output
                step_execution.action_metadata = action_result.metadata
                if action_result.error is not None:
                    step_execution.action_metadata = {
                        **step_execution.action_metadata,
                        "retryable": action_result.error.retryable,
                    }
                step_execution.duration_ms = action_result.duration_ms
                step_execution.retry_count = action_result.retry_count
                step_execution.http_status_code = action_result.status_code
                step_execution.completed_at = datetime.now(timezone.utc)
                if action_result.error is not None:
                    step_execution.error_code = action_result.error.code
                    step_execution.error_message = action_result.error.message

                log_execution_event(
                    "action_finished",
                    request_id=execution.request_id,
                    execution_id=execution.id,
                    workflow_id=execution.workflow_id,
                    tenant_id=tenant_id,
                    correlation_id=execution.correlation_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    step_id=step["id"],
                    action_type=action_type,
                    status=step_execution.status,
                    duration_ms=action_result.duration_ms,
                    retry_count=action_result.retry_count,
                    http_status_code=action_result.status_code,
                )

                if not action_result.success:
                    execution.error_code = action_result.error.code if action_result.error else "ACTION_EXECUTION_FAILED"
                    execution.error_message = action_result.error.message if action_result.error else "Workflow action failed."
                    if not (defer_retryable_action_failures and action_result.error and action_result.error.retryable):
                        transition_execution(execution, ExecutionStatus.FAILED)
                    record_execution_event(
                        self.db,
                        execution,
                        "step_failed",
                        job_id=job_id,
                        metadata={
                            "worker_id": worker_id,
                            "step_id": step["id"],
                            "action_type": action_type,
                            "error_code": execution.error_code,
                            "retryable": bool(action_result.error and action_result.error.retryable),
                        },
                    )
                    if execution.status == ExecutionStatus.FAILED.value:
                        record_execution_event(
                            self.db,
                            execution,
                            "execution_failed",
                            job_id=job_id,
                            metadata={"worker_id": worker_id, "error_code": execution.error_code},
                        )
                    self.db.commit()
                    return execution

                step_outputs[step["id"]] = action_result.output
                record_execution_event(
                    self.db,
                    execution,
                    "step_completed",
                    job_id=job_id,
                    metadata={
                        "worker_id": worker_id,
                        "step_id": step["id"],
                        "action_type": action_type,
                        "duration_ms": action_result.duration_ms,
                        "retry_count": action_result.retry_count,
                        "http_status_code": action_result.status_code,
                    },
                )
                self.db.commit()
                continue

            step_execution.status = "FAILED"
            step_execution.error_code = "STEP_TYPE_UNSUPPORTED"
            step_execution.error_message = f"Step type '{step_type}' is not implemented. Use a registered workflow action."
            step_execution.completed_at = datetime.now(timezone.utc)
            step_execution.duration_ms = elapsed_milliseconds(step_execution.started_at, step_execution.completed_at)
            transition_execution(execution, ExecutionStatus.FAILED)
            execution.error_code = step_execution.error_code
            execution.error_message = step_execution.error_message
            record_execution_event(
                self.db,
                execution,
                "step_failed",
                job_id=job_id,
                metadata={"worker_id": worker_id, "step_id": step["id"], "error_code": execution.error_code},
            )
            self.db.commit()
            return execution

        self.db.refresh(execution, attribute_names=["status", "cancel_requested_at"])
        if execution.cancel_requested_at is not None:
            transition_execution(execution, ExecutionStatus.CANCELLED)
            terminal_event = "execution_cancelled"
        else:
            transition_execution(execution, success_status)
            terminal_event = "execution_completed"
        record_execution_event(
            self.db,
            execution,
            terminal_event,
            job_id=job_id,
            metadata={"worker_id": worker_id, "status": execution.status},
        )
        self.db.commit()
        log_execution_event(
            "execution_finished",
            request_id=execution.request_id,
            execution_id=execution.id,
            workflow_id=execution.workflow_id,
            tenant_id=tenant_id,
            correlation_id=execution.correlation_id,
            job_id=job_id,
            worker_id=worker_id,
            status=execution.status,
        )
        return execution

    def retry_execution(self, execution_id: str, tenant_id: str, reason: str | None = None) -> WorkflowExecution:
        self.get_execution_for_tenant(tenant_id, execution_id)
        from app.services.execution_submission import ExecutionSubmissionService

        return ExecutionSubmissionService(self.db).submit_retry(
            tenant_id=tenant_id,
            execution_id=execution_id,
        ).execution
