"""human approval gates

Revision ID: 20261007_approvals
Revises: 20261006_integration_connections
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261007_approvals"
down_revision = "20261006_integration_connections"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "approvals",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("workflow_id", sa.String(), nullable=False),
        sa.Column("workflow_version_id", sa.String(), nullable=True),
        sa.Column("execution_id", sa.String(), nullable=False),
        sa.Column("step_execution_id", sa.String(), nullable=False),
        sa.Column("step_id", sa.String(255), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="PENDING"),
        sa.Column("action_type", sa.String(64), nullable=False),
        sa.Column("risk_level", sa.String(16), nullable=False, server_default="MEDIUM"),
        sa.Column("action_summary", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("requested_by", sa.String(), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_by", sa.String(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_reason", sa.String(1000), nullable=True),
        sa.Column("correlation_id", sa.String(255), nullable=False),
        sa.CheckConstraint("status IN ('PENDING','APPROVED','REJECTED','EXPIRED','CANCELLED')", name="ck_approvals_status"),
        sa.CheckConstraint("risk_level IN ('LOW','MEDIUM','HIGH','CRITICAL')", name="ck_approvals_risk_level"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workflow_id"], ["workflows.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workflow_version_id"], ["workflow_versions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["execution_id"], ["workflow_executions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["step_execution_id"], ["workflow_step_executions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["resolved_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("step_execution_id", name="uq_approvals_step_execution"),
    )
    op.create_index("ix_approvals_tenant_status_requested", "approvals", ["tenant_id", "status", "requested_at"])
    op.create_index("ix_approvals_execution_status", "approvals", ["execution_id", "status"])
    op.create_index("ix_approvals_workflow_status", "approvals", ["workflow_id", "status"])
    op.create_index("ix_approvals_status_expires", "approvals", ["status", "expires_at"])


def downgrade() -> None:
    op.drop_index("ix_approvals_status_expires", table_name="approvals")
    op.drop_index("ix_approvals_workflow_status", table_name="approvals")
    op.drop_index("ix_approvals_execution_status", table_name="approvals")
    op.drop_index("ix_approvals_tenant_status_requested", table_name="approvals")
    op.drop_table("approvals")
