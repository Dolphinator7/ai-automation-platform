from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.identity import CurrentIdentity, legacy_identity_headers_allowed, permission_for_request, resolve_identity
from app.config import settings
from app.models import Membership, Tenant, Workflow, WorkflowVersion


def get_current_identity(request: Request, db: Session = Depends(get_db)) -> CurrentIdentity:
    return resolve_identity(request, db)


def get_tenant_id(identity: CurrentIdentity = Depends(get_current_identity)) -> str:
    return identity.tenant_id


def get_actor_id(identity: CurrentIdentity = Depends(get_current_identity)) -> str | None:
    return identity.user_id


def get_webhook_tenant_id(workflow_id: str, request: Request, db: Session = Depends(get_db)) -> str:
    """Resolve production webhook scope from its globally unique workflow and required HMAC config."""
    if request.cookies.get("atlas_session"):
        identity = resolve_identity(request, db)
        workflow = db.query(Workflow).filter_by(id=workflow_id, tenant_id=identity.tenant_id).one_or_none()
        if workflow is None:
            raise HTTPException(404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."})
        return identity.tenant_id
    if legacy_identity_headers_allowed():
        tenant_id = request.headers.get("X-Tenant-ID")
        if not tenant_id:
            raise HTTPException(401, detail={"code": "TENANT_CONTEXT_MISSING", "message": "Tenant context is required."})
        return tenant_id
    if request.headers.get("X-Tenant-ID") or request.headers.get("X-Actor-ID"):
        raise HTTPException(403, detail={"code": "UNTRUSTED_IDENTITY_HEADER", "message": "Client identity headers are not accepted."})
    workflow = db.query(Workflow).filter_by(id=workflow_id).one_or_none()
    if workflow is None:
        raise HTTPException(404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "Workflow was not found."})
    version = db.query(WorkflowVersion).filter_by(id=workflow.published_version_id or workflow.current_version_id, workflow_id=workflow.id).one_or_none()
    trigger = ((version.definition or {}).get("trigger") or {}) if version else {}
    if workflow.status not in {"PUBLISHED", "ACTIVE"} or trigger.get("type") != "webhook" or not isinstance(trigger.get("signature"), dict):
        raise HTTPException(401, detail={"code": "SIGNED_WEBHOOK_REQUIRED", "message": "This webhook requires a configured signature."})
    return workflow.tenant_id


def get_current_membership(identity: CurrentIdentity = Depends(get_current_identity)) -> Membership:
    if identity.membership is None:
        raise HTTPException(401, detail={"code": "MEMBERSHIP_REQUIRED", "message": "An active organisation membership is required."})
    return identity.membership

def get_current_organisation(identity: CurrentIdentity = Depends(get_current_identity)) -> Tenant:
    if identity.tenant is None:
        raise HTTPException(401, detail={"code": "ORGANISATION_REQUIRED", "message": "An active organisation is required."})
    return identity.tenant

def require_permission(permission: str):
    def check(identity: CurrentIdentity = Depends(get_current_identity)) -> CurrentIdentity:
        if permission not in identity.permissions:
            raise HTTPException(403, detail={"code": "PERMISSION_DENIED", "message": "You do not have permission to perform this action."})
        return identity
    return check

def require_role(*roles: str):
    allowed = frozenset(role.upper() for role in roles)
    def check(identity: CurrentIdentity = Depends(get_current_identity)) -> CurrentIdentity:
        if identity.role not in allowed:
            raise HTTPException(403, detail={"code": "ROLE_REQUIRED", "message": "Your organisation role cannot perform this action."})
        return identity
    return check
