"""webhook trigger metadata

Revision ID: 20261001_webhook_trigger_metadata
Revises: 20260930_phase2
Create Date: 2026-09-30 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261001_webhook_trigger_metadata"
down_revision = "20260930_phase2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("workflow_executions") as batch_op:
        batch_op.add_column(sa.Column("correlation_id", sa.String(length=255), nullable=False, server_default=""))
        batch_op.add_column(sa.Column("payload", sa.JSON(), nullable=True))

    op.create_index(
        "ix_workflow_executions_correlation_id",
        "workflow_executions",
        ["tenant_id", "correlation_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_executions_correlation_id", table_name="workflow_executions")
    with op.batch_alter_table("workflow_executions") as batch_op:
        batch_op.drop_column("payload")
        batch_op.drop_column("correlation_id")
