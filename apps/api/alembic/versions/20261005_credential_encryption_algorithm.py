"""credential encryption algorithm metadata

Revision ID: 20261005_credential_encryption_algorithm
Revises: 20261004_credentials_and_workflow_publishing
Create Date: 2026-10-03 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261005_credential_encryption_algorithm"
down_revision = "20261004_credentials_and_workflow_publishing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("credentials") as batch_op:
        batch_op.add_column(sa.Column("encryption_algorithm", sa.String(length=32), nullable=False, server_default="FERNET"))


def downgrade() -> None:
    with op.batch_alter_table("credentials") as batch_op:
        batch_op.drop_column("encryption_algorithm")
