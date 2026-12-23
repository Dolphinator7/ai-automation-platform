"""worker heartbeats and safe operational error events

Revision ID: 20261009_observability
Revises: 20261008_ai_evaluations
"""
from alembic import op
import sqlalchemy as sa

revision = "20261009_observability"
down_revision = "20261008_ai_evaluations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=255), primary_key=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="HEALTHY"),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_job_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_successful_job_at", sa.DateTime(timezone=True)),
        sa.Column("last_failure_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_worker_heartbeats_status_heartbeat", "worker_heartbeats", ["status", "last_heartbeat_at"])
    op.create_table(
        "error_events",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True),
        sa.Column("correlation_id", sa.String(length=255)),
        sa.Column("execution_id", sa.String(), sa.ForeignKey("workflow_executions.id", ondelete="SET NULL")),
        sa.Column("workflow_id", sa.String(), sa.ForeignKey("workflows.id", ondelete="SET NULL")),
        sa.Column("step_id", sa.String(length=255)),
        sa.Column("error_code", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="ERROR"),
        sa.Column("message", sa.String(length=255), nullable=False),
        sa.Column("retryable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("metadata", sa.JSON(), nullable=False, server_default="{}"),
        sa.CheckConstraint("category IN ('VALIDATION','AUTHENTICATION','AUTHORISATION','INTEGRATION','AI_PROVIDER','AI_VALIDATION','WORKFLOW','QUEUE','DATABASE','SYSTEM')", name="ck_error_events_category"),
        sa.CheckConstraint("severity IN ('INFO','WARNING','ERROR','CRITICAL')", name="ck_error_events_severity"),
    )
    op.create_index("ix_error_events_tenant_occurred", "error_events", ["tenant_id", "occurred_at"])
    op.create_index("ix_error_events_category_occurred", "error_events", ["category", "occurred_at"])


def downgrade() -> None:
    op.drop_index("ix_error_events_category_occurred", table_name="error_events")
    op.drop_index("ix_error_events_tenant_occurred", table_name="error_events")
    op.drop_table("error_events")
    op.drop_index("ix_worker_heartbeats_status_heartbeat", table_name="worker_heartbeats")
    op.drop_table("worker_heartbeats")
