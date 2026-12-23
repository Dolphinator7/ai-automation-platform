"""enterprise identity, memberships, and opaque sessions

Revision ID: 20261012_enterprise_identity
Revises: 20261011_worker_activity
"""
from uuid import uuid4
from alembic import op
import sqlalchemy as sa

revision = "20261012_enterprise_identity"
down_revision = "20261011_worker_activity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("password_hash", sa.String(length=512), nullable=True))
    op.add_column("users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("identity_provider", sa.String(length=64), nullable=False, server_default="local"))
    op.add_column("users", sa.Column("external_subject", sa.String(length=255), nullable=True))
    op.create_index("uq_users_provider_subject", "users", ["identity_provider", "external_subject"], unique=True)
    op.create_table(
        "memberships",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.String(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="ACTIVE"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "tenant_id", name="uq_membership_user_tenant"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])
    op.create_index("ix_memberships_tenant_id", "memberships", ["tenant_id"])
    op.create_table(
        "auth_sessions",
        sa.Column("token_hash", sa.String(length=64), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"])
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, tenant_id, role, status, created_at, updated_at FROM users")).mappings()
    for row in rows:
        bind.execute(sa.text("""INSERT INTO memberships (id, user_id, tenant_id, role, status, created_at, updated_at)
            VALUES (:id, :user_id, :tenant_id, :role, :status, :created_at, :updated_at)"""), {
            "id": str(uuid4()), "user_id": row["id"], "tenant_id": row["tenant_id"],
            "role": row["role"] or "VIEWER", "status": row["status"] or "ACTIVE",
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        })


def downgrade() -> None:
    op.drop_index("ix_auth_sessions_expires_at", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions")
    op.drop_table("auth_sessions")
    op.drop_index("ix_memberships_tenant_id", table_name="memberships")
    op.drop_index("ix_memberships_user_id", table_name="memberships")
    op.drop_table("memberships")
    op.drop_column("users", "last_login_at")
    op.drop_index("uq_users_provider_subject", table_name="users")
    op.drop_column("users", "external_subject")
    op.drop_column("users", "identity_provider")
    op.drop_column("users", "password_hash")
