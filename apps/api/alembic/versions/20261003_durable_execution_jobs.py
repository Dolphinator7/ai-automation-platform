"""durable asynchronous execution jobs and events

Revision ID: 20261003_durable_execution_jobs
Revises: 20261002_action_execution_metadata
Create Date: 2026-10-02 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261003_durable_execution_jobs"
down_revision = "20261002_action_execution_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("workflow_executions") as batch_op:
        batch_op.add_column(sa.Column("request_id", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "execution_jobs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("execution_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="QUEUED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=255), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["execution_id"], ["workflow_executions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("execution_id", name="uq_execution_jobs_execution_id"),
    )
    op.create_index("ix_execution_jobs_ready", "execution_jobs", ["status", "available_at", "created_at"], unique=False)
    op.create_index("ix_execution_jobs_tenant_created", "execution_jobs", ["tenant_id", "created_at"], unique=False)
    op.create_index("ix_execution_jobs_execution", "execution_jobs", ["execution_id"], unique=False)
    op.create_index("ix_execution_jobs_worker_lock", "execution_jobs", ["status", "locked_at", "locked_by"], unique=False)

    op.create_table(
        "execution_events",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("execution_id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["execution_id"], ["workflow_executions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["execution_jobs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_execution_events_tenant_created", "execution_events", ["tenant_id", "created_at"], unique=False)
    op.create_index("ix_execution_events_execution_created", "execution_events", ["execution_id", "created_at"], unique=False)
    op.create_index("ix_execution_events_job", "execution_events", ["job_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_execution_events_job", table_name="execution_events")
    op.drop_index("ix_execution_events_execution_created", table_name="execution_events")
    op.drop_index("ix_execution_events_tenant_created", table_name="execution_events")
    op.drop_table("execution_events")

    op.drop_index("ix_execution_jobs_worker_lock", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_execution", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_tenant_created", table_name="execution_jobs")
    op.drop_index("ix_execution_jobs_ready", table_name="execution_jobs")
    op.drop_table("execution_jobs")

    with op.batch_alter_table("workflow_executions") as batch_op:
        batch_op.drop_column("cancel_requested_at")
        batch_op.drop_column("request_id")
