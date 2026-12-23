"""tenant credentials and immutable workflow publishing

Revision ID: 20261004_credentials_and_workflow_publishing
Revises: 20261003_durable_execution_jobs
Create Date: 2026-10-03 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261004_credentials_and_workflow_publishing"
down_revision = "20261003_durable_execution_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("workflows") as batch_op:
        batch_op.add_column(sa.Column("published_version_id", sa.String(), nullable=True))

    with op.batch_alter_table("workflow_versions") as batch_op:
        batch_op.add_column(sa.Column("name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("description", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("status", sa.String(length=32), nullable=False, server_default="DRAFT"))
        batch_op.add_column(sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_unique_constraint("uq_workflow_version_number", ["workflow_id", "version"])

    op.execute(
        sa.text(
            "UPDATE workflow_versions SET name = "
            "(SELECT workflows.name FROM workflows WHERE workflows.id = workflow_versions.workflow_id), "
            "description = "
            "(SELECT workflows.description FROM workflows WHERE workflows.id = workflow_versions.workflow_id)"
        )
    )
    op.execute(
        sa.text(
            "UPDATE workflows SET published_version_id = current_version_id "
            "WHERE status = 'ACTIVE' AND current_version_id IS NOT NULL"
        )
    )
    op.execute(
        sa.text(
            "UPDATE workflow_versions SET status = 'PUBLISHED', published_at = created_at "
            "WHERE id IN (SELECT published_version_id FROM workflows WHERE published_version_id IS NOT NULL)"
        )
    )
    op.execute(sa.text("UPDATE workflows SET status = 'PUBLISHED' WHERE status = 'ACTIVE'"))
    op.execute(
        sa.text(
            "UPDATE workflow_versions SET status = 'ARCHIVED', archived_at = created_at "
            "WHERE id IN (SELECT current_version_id FROM workflows WHERE status = 'INACTIVE' AND current_version_id IS NOT NULL)"
        )
    )
    op.execute(sa.text("UPDATE workflows SET status = 'ARCHIVED' WHERE status = 'INACTIVE'"))

    op.create_table(
        "credentials",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("secret_ciphertext", sa.Text(), nullable=False),
        sa.Column("encryption_key_version", sa.String(length=32), nullable=False, server_default="v1"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ACTIVE"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_credentials_tenant_name"),
    )
    op.create_index("ix_credentials_tenant_status", "credentials", ["tenant_id", "status"], unique=False)

    op.create_table(
        "credential_usage",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("credential_id", sa.String(length=36), nullable=False),
        sa.Column("execution_id", sa.String(), nullable=True),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["execution_id"], ["workflow_executions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_credential_usage_tenant_created", "credential_usage", ["tenant_id", "used_at"], unique=False)
    op.create_index("ix_credential_usage_credential", "credential_usage", ["credential_id", "used_at"], unique=False)
    op.create_index("ix_credential_usage_execution", "credential_usage", ["execution_id"], unique=False)

    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=255), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_events_tenant_created", "audit_events", ["tenant_id", "created_at"], unique=False)
    op.create_index("ix_audit_events_entity", "audit_events", ["entity_type", "entity_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_audit_events_entity", table_name="audit_events")
    op.drop_index("ix_audit_events_tenant_created", table_name="audit_events")
    op.drop_table("audit_events")

    op.drop_index("ix_credential_usage_execution", table_name="credential_usage")
    op.drop_index("ix_credential_usage_credential", table_name="credential_usage")
    op.drop_index("ix_credential_usage_tenant_created", table_name="credential_usage")
    op.drop_table("credential_usage")

    op.drop_index("ix_credentials_tenant_status", table_name="credentials")
    op.drop_table("credentials")

    op.execute(sa.text("UPDATE workflows SET status = 'ACTIVE' WHERE status = 'PUBLISHED'"))
    op.execute(sa.text("UPDATE workflows SET status = 'INACTIVE' WHERE status = 'ARCHIVED'"))

    with op.batch_alter_table("workflow_versions") as batch_op:
        batch_op.drop_constraint("uq_workflow_version_number", type_="unique")
        batch_op.drop_column("archived_at")
        batch_op.drop_column("published_at")
        batch_op.drop_column("status")
        batch_op.drop_column("description")
        batch_op.drop_column("name")

    with op.batch_alter_table("workflows") as batch_op:
        batch_op.drop_column("published_version_id")
