from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
from uuid import uuid4

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AuthSession, AuditEvent, Membership, Tenant, User
from app.observability.logging import correlation_context, safe_identifier

ROLES = {"OWNER", "ADMIN", "MEMBER", "OPERATOR", "DEVELOPER", "VIEWER"}
ALL_PERMISSIONS = {
    "organisation.read", "organisation.manage", "users.read", "users.manage",
    "workflows.read", "workflows.create", "workflows.edit", "workflows.publish", "workflows.delete",
    "executions.read", "executions.run", "executions.cancel",
    "credentials.read", "credentials.manage", "integrations.read", "integrations.manage",
    "approvals.read", "approvals.decide", "evaluations.read", "evaluations.run", "observability.read",
}
ROLE_PERMISSIONS = {
    "OWNER": frozenset(ALL_PERMISSIONS),
    "ADMIN": frozenset(ALL_PERMISSIONS),
    "MEMBER": frozenset({
        "organisation.read", "users.read", "workflows.read", "workflows.create", "workflows.edit",
        "executions.read", "executions.run", "credentials.read", "integrations.read",
        "approvals.read", "evaluations.read", "observability.read",
    }),
    "OPERATOR": frozenset({"organisation.read", "users.read", "workflows.read", "executions.read", "executions.run", "executions.cancel", "credentials.read", "integrations.read", "approvals.read", "approvals.decide", "evaluations.read", "observability.read"}),
    "DEVELOPER": frozenset({"organisation.read", "workflows.read", "workflows.create", "workflows.edit", "workflows.publish", "executions.read", "executions.run", "credentials.read", "integrations.read", "approvals.read", "evaluations.read", "evaluations.run", "observability.read"}),
    "VIEWER": frozenset({"organisation.read", "users.read", "workflows.read", "executions.read", "credentials.read", "integrations.read", "approvals.read", "evaluations.read", "observability.read"}),
}

# Endpoint names are centralized here so every existing tenant-scoped route is authorized consistently.
ROUTE_PERMISSION = {
    "create_workflow": "workflows.create", "duplicate_workflow": "workflows.create", "list_workflows": "workflows.read", "get_workflow": "workflows.read", "get_workflow_version": "workflows.read", "list_workflow_versions": "workflows.read",
    "create_workflow_draft": "workflows.edit", "update_workflow_draft": "workflows.edit", "validate_workflow_draft": "workflows.edit", "create_workflow_version": "workflows.edit", "activate_workflow": "workflows.edit", "deactivate_workflow": "workflows.edit", "publish_workflow": "workflows.publish", "archive_workflow": "workflows.delete", "execute_workflow": "executions.run", "trigger_workflow_manually": "executions.run", "trigger_workflow_webhook": "executions.run",
    "list_executions": "executions.read", "get_execution": "executions.read", "retry_execution": "executions.run", "cancel_execution": "executions.cancel",
    "list_credentials": "credentials.read", "get_credential": "credentials.read", "list_credential_usage": "credentials.read", "create_credential": "credentials.manage", "update_credential": "credentials.manage", "rotate_credential": "credentials.manage", "revoke_credential": "credentials.manage", "delete_credential": "credentials.manage",
    "list_integrations": "integrations.read", "get_integration": "integrations.read", "create_integration": "integrations.manage", "update_integration": "integrations.manage", "delete_integration": "integrations.manage", "test_integration": "integrations.manage", "enable_integration": "integrations.manage", "disable_integration": "integrations.manage",
    "list_approvals": "approvals.read", "get_approval": "approvals.read", "approve": "approvals.decide", "reject": "approvals.decide",
    "list_datasets": "evaluations.read", "get_dataset": "evaluations.read", "list_runs": "evaluations.read", "get_run": "evaluations.read", "get_results": "evaluations.read", "create_dataset": "evaluations.run", "create_dataset_version": "evaluations.run", "create_run": "evaluations.run", "cancel_run": "evaluations.run", "create_quality_gate": "evaluations.run",
    "summary": "observability.read", "executions": "observability.read", "errors": "observability.read", "workers": "observability.read", "queue": "observability.read", "health": "observability.read",
    "me": "users.read", "list_organisations": "organisation.read", "create_organisation": "organisation.manage", "get_organisation": "organisation.read", "update_organisation": "organisation.manage", "list_members": "users.read", "add_member": "users.manage", "update_member": "users.manage", "remove_member": "users.manage",
}

@dataclass(frozen=True)
class CurrentIdentity:
    user_id: str | None
    tenant_id: str
    role: str | None
    permissions: frozenset[str]
    authenticated: bool
    user: User | None = None
    membership: Membership | None = None
    tenant: Tenant | None = None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$" + salt.hex() + "$" + digest.hex()


def verify_password(password: str, encoded: str | None) -> bool:
    if not encoded:
        return False
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "scrypt" or int(n) != 16384 or int(r) != 8 or int(p) != 1:
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def session_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def legacy_identity_headers_allowed() -> bool:
    return settings.app_env.strip().lower() in {"development", "test"} and settings.auth_mode in {"development", "test"}


def record_security_event(db: Session, tenant_id: str, actor_id: str | None, action: str, result: str, resource_id: str = "-") -> None:
    correlation_id = correlation_context.get()
    safe_correlation = safe_identifier(correlation_id) if correlation_id else None
    metadata = {"action": action, "result": result}
    if safe_correlation:
        metadata["correlation_id"] = safe_correlation
    db.add(AuditEvent(id=str(uuid4()), tenant_id=tenant_id, actor_id=actor_id, event_type=action,
                      entity_type="IDENTITY", entity_id=resource_id, event_metadata=metadata))
    db.commit()


def permission_for_request(request: Request) -> str:
    route = request.scope.get("route")
    name = getattr(route, "name", None)
    if name == "webhook_trigger":
        return "workflows.read"
    permission = ROUTE_PERMISSION.get(name)
    if permission is None:
        # Fail closed when a new tenant-scoped route has not been assigned a permission.
        raise HTTPException(status_code=403, detail={"code": "PERMISSION_NOT_CONFIGURED", "message": "This operation is not available."})
    return permission


def resolve_identity(request: Request, db: Session) -> CurrentIdentity:
    token = request.cookies.get("atlas_session")
    tenant_header = request.headers.get("X-Tenant-ID")
    actor_header = request.headers.get("X-Actor-ID")
    if legacy_identity_headers_allowed() and not token:
        tenant_id = tenant_header
        if not tenant_id:
            raise HTTPException(status_code=401, detail={"code": "IDENTITY_REQUIRED", "message": "Sign in to continue."})
        return CurrentIdentity(actor_header, tenant_id, "OWNER", ROLE_PERMISSIONS["OWNER"], False)
    if not legacy_identity_headers_allowed() and (tenant_header or actor_header):
        raise HTTPException(status_code=403, detail={"code": "UNTRUSTED_IDENTITY_HEADER", "message": "Client identity headers are not accepted."})
    if not token:
        raise HTTPException(status_code=401, detail={"code": "AUTHENTICATION_REQUIRED", "message": "Authentication is required."})
    session = db.query(AuthSession).filter_by(token_hash=session_token_hash(token), revoked_at=None).first()
    now = datetime.now(timezone.utc)
    if session is None or (session.expires_at.replace(tzinfo=timezone.utc) if session.expires_at.tzinfo is None else session.expires_at) <= now:
        raise HTTPException(status_code=401, detail={"code": "SESSION_INVALID", "message": "Authentication is required."})
    user = db.query(User).filter_by(id=session.user_id, status="ACTIVE").first()
    if user is None:
        raise HTTPException(status_code=401, detail={"code": "SESSION_INVALID", "message": "Authentication is required."})
    memberships = db.query(Membership).join(Tenant).filter(Membership.user_id == user.id, Membership.status == "ACTIVE", Tenant.status == "ACTIVE").all()
    requested_org = request.headers.get("X-Organisation-ID") or request.path_params.get("organisation_id") or request.path_params.get("tenant_id")
    if requested_org:
        membership = next((m for m in memberships if m.tenant_id == requested_org), None)
    elif len(memberships) == 1:
        membership = memberships[0]
    else:
        membership = None
    if membership is None:
        raise HTTPException(status_code=403, detail={"code": "ORGANISATION_ACCESS_DENIED", "message": "Select an organisation you belong to."})
    tenant = db.query(Tenant).filter_by(id=membership.tenant_id, status="ACTIVE").first()
    if tenant is None:
        raise HTTPException(status_code=403, detail={"code": "ORGANISATION_ACCESS_DENIED", "message": "Organisation access is unavailable."})
    identity = CurrentIdentity(user.id, tenant.id, membership.role, ROLE_PERMISSIONS.get(membership.role, frozenset()), True, user, membership, tenant)
    permission = permission_for_request(request)
    if permission not in identity.permissions:
        record_security_event(db, tenant.id, user.id, "permission_denied", "DENIED", getattr(request.scope.get("route"), "name", "unknown"))
        raise HTTPException(status_code=403, detail={"code": "PERMISSION_DENIED", "message": "You do not have permission to perform this action."})
    return identity


def issue_session(db: Session, user: User) -> tuple[str, datetime]:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=settings.session_ttl_hours)
    db.add(AuthSession(token_hash=session_token_hash(token), user_id=user.id, expires_at=expires))
    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    return token, expires
