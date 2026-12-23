"""tenant integration connections

Revision ID: 20261006_integration_connections
Revises: 20261005_credential_encryption_algorithm
Create Date: 2026-10-06 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261006_integration_connections"
down_revision = "20261005_credential_encryption_algorithm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "integration_connections",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("credential_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ACTIVE"),
        sa.Column("configuration", sa.JSON(), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["credential_id"], ["credentials.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "provider", "name", name="uq_integration_connections_tenant_provider_name"),
    )
    op.create_index("ix_integration_connections_tenant_status", "integration_connections", ["tenant_id", "status"], unique=False)
    op.create_index("ix_integration_connections_provider_status", "integration_connections", ["provider", "status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_integration_connections_provider_status", table_name="integration_connections")
    op.drop_index("ix_integration_connections_tenant_status", table_name="integration_connections")
    op.drop_table("integration_connections")
