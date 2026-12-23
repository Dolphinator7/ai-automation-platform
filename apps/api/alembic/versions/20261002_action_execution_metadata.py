"""action execution metadata

Revision ID: 20261002_action_execution_metadata
Revises: 20261001_webhook_trigger_metadata
Create Date: 2026-10-01 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261002_action_execution_metadata"
down_revision = "20261001_webhook_trigger_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("workflow_step_executions") as batch_op:
        batch_op.add_column(sa.Column("action_type", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("duration_ms", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("http_status_code", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("metadata", sa.JSON(), nullable=True))

    op.create_index(
        "ix_workflow_step_executions_action_type",
        "workflow_step_executions",
        ["action_type"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_step_executions_action_type", table_name="workflow_step_executions")
    with op.batch_alter_table("workflow_step_executions") as batch_op:
        batch_op.drop_column("metadata")
        batch_op.drop_column("http_status_code")
        batch_op.drop_column("retry_count")
        batch_op.drop_column("duration_ms")
        batch_op.drop_column("action_type")
