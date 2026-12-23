"""record worker start and active job context

Revision ID: 20261011_worker_activity
Revises: 20261010_eval_correlation
"""
from alembic import op
import sqlalchemy as sa

revision = "20261011_worker_activity"
down_revision = "20261010_eval_correlation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("worker_heartbeats", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("worker_heartbeats", sa.Column("current_job_id", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("worker_heartbeats", "current_job_id")
    op.drop_column("worker_heartbeats", "started_at")
