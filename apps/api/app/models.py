from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, CheckConstraint, Float
from sqlalchemy.orm import relationship

from app.database import Base


class Tenant(Base):
    __tablename__ = "tenants"

    id = Column(String, primary_key=True)
    name = Column(String(255), nullable=False)
    slug = Column(String(120), unique=True, nullable=False)
    status = Column(String(32), default="ACTIVE", nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (Index("uq_users_provider_subject", "identity_provider", "external_subject", unique=True),)

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    email = Column(String(255), unique=True, nullable=False)
    display_name = Column(String(255), nullable=False)
    role = Column(String(32), default="VIEWER", nullable=False)
    status = Column(String(32), default="ACTIVE", nullable=False)
    password_hash = Column(String(512), nullable=True)
    identity_provider = Column(String(64), default="local", nullable=False)
    external_subject = Column(String(255), nullable=True)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    tenant = relationship("Tenant")


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "tenant_id", name="uq_membership_user_tenant"),)

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(32), nullable=False)
    status = Column(String(32), default="ACTIVE", nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    user = relationship("User")
    tenant = relationship("Tenant")


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    token_hash = Column(String(64), primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)


class Workflow(Base):
    __tablename__ = "workflows"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    status = Column(String(32), default="DRAFT", nullable=False)
    current_version_id = Column(String, nullable=True)
    published_version_id = Column(String, nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    tenant = relationship("Tenant")
    creator = relationship("User")


class WorkflowVersion(Base):
    __tablename__ = "workflow_versions"

    id = Column(String, primary_key=True)
    workflow_id = Column(String, ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False)
    version = Column(Integer, nullable=False)
    name = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    status = Column(String(32), default="DRAFT", nullable=False)
    definition = Column(JSON, nullable=False)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    published_at = Column(DateTime(timezone=True), nullable=True)
    archived_at = Column(DateTime(timezone=True), nullable=True)

    workflow = relationship("Workflow")
    creator = relationship("User")

    __table_args__ = (
        UniqueConstraint("workflow_id", "version", name="uq_workflow_version_number"),
        {"sqlite_autoincrement": True},
    )


class Credential(Base):
    __tablename__ = "credentials"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_credentials_tenant_name"),
        Index("ix_credentials_tenant_status", "tenant_id", "status"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(160), nullable=False)
    provider = Column(String(80), nullable=False)
    description = Column(Text, nullable=True)
    secret_ciphertext = Column(Text, nullable=False)
    encryption_algorithm = Column(String(32), default="FERNET", nullable=False)
    encryption_key_version = Column(String(32), default="v1", nullable=False)
    version = Column(Integer, default=1, nullable=False)
    status = Column(String(32), default="ACTIVE", nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)

    tenant = relationship("Tenant")


class IntegrationConnection(Base):
    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "provider", "name", name="uq_integration_connections_tenant_provider_name"),
        Index("ix_integration_connections_tenant_status", "tenant_id", "status"),
        Index("ix_integration_connections_provider_status", "provider", "status"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    provider = Column(String(80), nullable=False)
    name = Column(String(160), nullable=False)
    credential_id = Column(String, ForeignKey("credentials.id", ondelete="RESTRICT"), nullable=False)
    status = Column(String(32), default="ACTIVE", nullable=False)
    configuration = Column(JSON, nullable=False, default=dict)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    tenant = relationship("Tenant")
    credential = relationship("Credential")


class CredentialUsage(Base):
    __tablename__ = "credential_usage"
    __table_args__ = (
        Index("ix_credential_usage_tenant_created", "tenant_id", "used_at"),
        Index("ix_credential_usage_credential", "credential_id", "used_at"),
        Index("ix_credential_usage_execution", "execution_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    credential_id = Column(String(36), nullable=False)
    execution_id = Column(String, ForeignKey("workflow_executions.id", ondelete="SET NULL"), nullable=True)
    action_type = Column(String(64), nullable=False)
    used_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    tenant = relationship("Tenant")
    execution = relationship("WorkflowExecution")


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_tenant_created", "tenant_id", "created_at"),
        Index("ix_audit_events_entity", "entity_type", "entity_id", "created_at"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    actor_id = Column(String, nullable=True)
    event_type = Column(String(64), nullable=False)
    entity_type = Column(String(64), nullable=False)
    entity_id = Column(String(255), nullable=False)
    event_metadata = Column("metadata", JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    tenant = relationship("Tenant")


class WorkflowExecution(Base):
    __tablename__ = "workflow_executions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "workflow_id", "idempotency_key", name="uq_execution_idempotency"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    workflow_id = Column(String, ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False)
    workflow_version_id = Column(String, ForeignKey("workflow_versions.id", ondelete="SET NULL"), nullable=True)
    status = Column(String(32), default="QUEUED", nullable=False)
    trigger_type = Column(String(32), nullable=False)
    idempotency_key = Column(String(255), nullable=True)
    correlation_id = Column(String(255), nullable=False, default=lambda: str(uuid4()))
    request_id = Column(String(255), nullable=True)
    payload = Column(JSON, nullable=True)
    retry_count = Column(Integer, default=0, nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    cancel_requested_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    error_code = Column(String(255), nullable=True)
    error_message = Column(Text, nullable=True)

    tenant = relationship("Tenant")
    workflow = relationship("Workflow")
    workflow_version = relationship("WorkflowVersion")


class ExecutionJob(Base):
    __tablename__ = "execution_jobs"
    __table_args__ = (
        UniqueConstraint("execution_id", name="uq_execution_jobs_execution_id"),
        Index("ix_execution_jobs_ready", "status", "available_at", "created_at"),
        Index("ix_execution_jobs_tenant_created", "tenant_id", "created_at"),
        Index("ix_execution_jobs_execution", "execution_id"),
        Index("ix_execution_jobs_worker_lock", "status", "locked_at", "locked_by"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    execution_id = Column(String, ForeignKey("workflow_executions.id", ondelete="CASCADE"), nullable=False)
    status = Column(String(32), default="QUEUED", nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    available_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    locked_at = Column(DateTime(timezone=True), nullable=True)
    locked_by = Column(String(255), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    tenant = relationship("Tenant")
    execution = relationship("WorkflowExecution")


class ExecutionEvent(Base):
    __tablename__ = "execution_events"
    __table_args__ = (
        Index("ix_execution_events_tenant_created", "tenant_id", "created_at"),
        Index("ix_execution_events_execution_created", "execution_id", "created_at"),
        Index("ix_execution_events_job", "job_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    execution_id = Column(String, ForeignKey("workflow_executions.id", ondelete="CASCADE"), nullable=False)
    job_id = Column(String, ForeignKey("execution_jobs.id", ondelete="SET NULL"), nullable=True)
    event_type = Column(String(64), nullable=False)
    event_metadata = Column("metadata", JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    tenant = relationship("Tenant")
    execution = relationship("WorkflowExecution")
    job = relationship("ExecutionJob")


class WorkflowStepExecution(Base):
    __tablename__ = "workflow_step_executions"

    id = Column(String, primary_key=True)
    execution_id = Column(String, ForeignKey("workflow_executions.id", ondelete="CASCADE"), nullable=False)
    step_id = Column(String(255), nullable=False)
    step_type = Column(String(64), nullable=False)
    action_type = Column(String(64), nullable=True)
    status = Column(String(32), default="QUEUED", nullable=False)
    attempt = Column(Integer, default=1, nullable=False)
    duration_ms = Column(Integer, nullable=True)
    retry_count = Column(Integer, default=0, nullable=False)
    http_status_code = Column(Integer, nullable=True)
    action_metadata = Column("metadata", JSON, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    input = Column(JSON, nullable=True)
    output = Column(JSON, nullable=True)
    error_code = Column(String(255), nullable=True)
    error_message = Column(Text, nullable=True)

    execution = relationship("WorkflowExecution")


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("step_execution_id", name="uq_approvals_step_execution"),
        CheckConstraint("status IN ('PENDING','APPROVED','REJECTED','EXPIRED','CANCELLED')", name="ck_approvals_status"),
        CheckConstraint("risk_level IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="ck_approvals_risk_level"),
        Index("ix_approvals_tenant_status_requested", "tenant_id", "status", "requested_at"),
        Index("ix_approvals_execution_status", "execution_id", "status"),
        Index("ix_approvals_workflow_status", "workflow_id", "status"),
        Index("ix_approvals_status_expires", "status", "expires_at"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    workflow_id = Column(String, ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False)
    workflow_version_id = Column(String, ForeignKey("workflow_versions.id", ondelete="SET NULL"), nullable=True)
    execution_id = Column(String, ForeignKey("workflow_executions.id", ondelete="CASCADE"), nullable=False)
    step_execution_id = Column(String, ForeignKey("workflow_step_executions.id", ondelete="CASCADE"), nullable=False)
    step_id = Column(String(255), nullable=False)
    status = Column(String(32), nullable=False, default="PENDING")
    action_type = Column(String(64), nullable=False)
    risk_level = Column(String(16), nullable=False, default="MEDIUM")
    action_summary = Column(JSON, nullable=False, default=dict)
    reason = Column(String(1000), nullable=False)
    requested_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    requested_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime(timezone=True), nullable=False)
    resolved_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    resolution_reason = Column(String(1000), nullable=True)
    correlation_id = Column(String(255), nullable=False)

    tenant = relationship("Tenant")
    workflow = relationship("Workflow")
    execution = relationship("WorkflowExecution")
    step_execution = relationship("WorkflowStepExecution")


class EvaluationDataset(Base):
    __tablename__ = "evaluation_datasets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_evaluation_datasets_tenant_name"),
        CheckConstraint("task_type IN ('CLASSIFICATION','EXTRACTION')", name="ck_evaluation_datasets_task_type"),
        Index("ix_evaluation_datasets_tenant_status", "tenant_id", "status"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(200), nullable=False)
    description = Column(String(1000), nullable=True)
    task_type = Column(String(32), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    status = Column(String(32), nullable=False, default="ACTIVE")
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    tenant = relationship("Tenant")


class EvaluationDatasetVersion(Base):
    __tablename__ = "evaluation_dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "version", name="uq_evaluation_dataset_versions_number"),
        CheckConstraint("task_type IN ('CLASSIFICATION','EXTRACTION')", name="ck_evaluation_dataset_versions_task_type"),
        Index("ix_evaluation_dataset_versions_tenant_dataset", "tenant_id", "dataset_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    dataset_id = Column(String, ForeignKey("evaluation_datasets.id", ondelete="CASCADE"), nullable=False)
    version = Column(Integer, nullable=False)
    task_type = Column(String(32), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    used_at = Column(DateTime(timezone=True), nullable=True)

    dataset = relationship("EvaluationDataset")


class EvaluationCase(Base):
    __tablename__ = "evaluation_cases"
    __table_args__ = (
        UniqueConstraint("dataset_version_id", "case_key", name="uq_evaluation_cases_version_key"),
        Index("ix_evaluation_cases_tenant_version", "tenant_id", "dataset_version_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    dataset_version_id = Column(String, ForeignKey("evaluation_dataset_versions.id", ondelete="CASCADE"), nullable=False)
    case_key = Column(String(120), nullable=False)
    input = Column(JSON, nullable=False)
    expected_output = Column(JSON, nullable=False)
    case_metadata = Column("metadata", JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    dataset_version = relationship("EvaluationDatasetVersion")


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (
        CheckConstraint("status IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED')", name="ck_evaluation_runs_status"),
        Index("ix_evaluation_runs_tenant_created", "tenant_id", "created_at"),
        Index("ix_evaluation_runs_status_created", "status", "created_at"),
        Index("ix_evaluation_runs_dataset_created", "dataset_version_id", "created_at"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    dataset_version_id = Column(String, ForeignKey("evaluation_dataset_versions.id", ondelete="RESTRICT"), nullable=False)
    provider = Column(String(64), nullable=False)
    model = Column(String(120), nullable=False)
    correlation_id = Column(String(255), nullable=True)
    status = Column(String(32), nullable=False, default="QUEUED")
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    total_cases = Column(Integer, nullable=False, default=0)
    passed_cases = Column(Integer, nullable=False, default=0)
    failed_cases = Column(Integer, nullable=False, default=0)
    score = Column(Float, nullable=True)
    metrics = Column(JSON, nullable=False, default=dict)
    invocation_metadata = Column(JSON, nullable=False, default=dict)
    attempts = Column(Integer, nullable=False, default=0)
    locked_at = Column(DateTime(timezone=True), nullable=True)
    locked_by = Column(String(255), nullable=True)
    error_code = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    cancel_requested_at = Column(DateTime(timezone=True), nullable=True)

    dataset_version = relationship("EvaluationDatasetVersion")


class EvaluationCaseResult(Base):
    __tablename__ = "evaluation_case_results"
    __table_args__ = (
        UniqueConstraint("evaluation_run_id", "case_id", name="uq_evaluation_case_results_run_case"),
        CheckConstraint("status IN ('PASSED','FAILED','SCHEMA_FAILED','PROVIDER_FAILED')", name="ck_evaluation_case_results_status"),
        Index("ix_evaluation_case_results_run_status", "evaluation_run_id", "status"),
        Index("ix_evaluation_case_results_tenant_run", "tenant_id", "evaluation_run_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    evaluation_run_id = Column(String, ForeignKey("evaluation_runs.id", ondelete="CASCADE"), nullable=False)
    case_id = Column(String, ForeignKey("evaluation_cases.id", ondelete="RESTRICT"), nullable=False)
    status = Column(String(32), nullable=False)
    expected_output = Column(JSON, nullable=False)
    validated_output = Column(JSON, nullable=True)
    score = Column(Float, nullable=False, default=0.0)
    metrics = Column(JSON, nullable=False, default=dict)
    latency_ms = Column(Integer, nullable=True)
    error_code = Column(String(64), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    evaluation_run = relationship("EvaluationRun")
    case = relationship("EvaluationCase")


class EvaluationQualityGate(Base):
    __tablename__ = "evaluation_quality_gates"
    __table_args__ = (
        CheckConstraint("status IN ('PASSED','FAILED')", name="ck_evaluation_quality_gates_status"),
        CheckConstraint("minimum_score >= 0 AND minimum_score <= 1", name="ck_evaluation_quality_gates_minimum"),
        Index("ix_evaluation_quality_gates_tenant_created", "tenant_id", "created_at"),
        Index("ix_evaluation_quality_gates_run", "evaluation_run_id"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    evaluation_run_id = Column(String, ForeignKey("evaluation_runs.id", ondelete="CASCADE"), nullable=False)
    minimum_score = Column(Float, nullable=False)
    actual_score = Column(Float, nullable=True)
    status = Column(String(16), nullable=False)
    reason_code = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    evaluation_run = relationship("EvaluationRun")


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    __table_args__ = (Index("ix_worker_heartbeats_status_heartbeat", "status", "last_heartbeat_at"),)

    worker_id = Column(String(255), primary_key=True)
    status = Column(String(24), nullable=False, default="HEALTHY")
    started_at = Column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=False)
    current_job_count = Column(Integer, nullable=False, default=0)
    current_job_id = Column(String(255), nullable=True)
    last_successful_job_at = Column(DateTime(timezone=True), nullable=True)
    last_failure_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False)


class ErrorEvent(Base):
    __tablename__ = "error_events"
    __table_args__ = (
        CheckConstraint("category IN ('VALIDATION','AUTHENTICATION','AUTHORISATION','INTEGRATION','AI_PROVIDER','AI_VALIDATION','WORKFLOW','QUEUE','DATABASE','SYSTEM')", name="ck_error_events_category"),
        CheckConstraint("severity IN ('INFO','WARNING','ERROR','CRITICAL')", name="ck_error_events_severity"),
        Index("ix_error_events_tenant_occurred", "tenant_id", "occurred_at"),
        Index("ix_error_events_category_occurred", "category", "occurred_at"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True)
    correlation_id = Column(String(255), nullable=True)
    execution_id = Column(String, ForeignKey("workflow_executions.id", ondelete="SET NULL"), nullable=True)
    workflow_id = Column(String, ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True)
    step_id = Column(String(255), nullable=True)
    error_code = Column(String(64), nullable=False)
    category = Column(String(32), nullable=False)
    severity = Column(String(16), nullable=False, default="ERROR")
    message = Column(String(255), nullable=False)
    retryable = Column(Boolean, nullable=False, default=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    event_metadata = Column("metadata", JSON, nullable=False, default=dict)
