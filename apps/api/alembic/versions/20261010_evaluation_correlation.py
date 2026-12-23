"""propagate request correlation to evaluation runs

Revision ID: 20261010_eval_correlation
Revises: 20261009_observability
"""
from alembic import op
import sqlalchemy as sa

revision = "20261010_eval_correlation"
down_revision = "20261009_observability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("evaluation_runs", sa.Column("correlation_id", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("evaluation_runs", "correlation_id")
