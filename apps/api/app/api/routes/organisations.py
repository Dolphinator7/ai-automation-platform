from __future__ import annotations

import re
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_identity
from app.database import get_db
from app.identity import CurrentIdentity, ROLE_PERMISSIONS, ROLES, record_security_event
from app.models import Membership, Tenant, User

router = APIRouter(prefix="/organisations", tags=["organisations"])
ROLE_PATTERN = "^(" + "|".join(sorted(ROLES)) + ")$"

class OrganisationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=255)

class OrganisationUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=255)

class MemberCreate(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    role: str = Field(default="VIEWER", pattern=ROLE_PATTERN)

class MemberUpdate(BaseModel):
    role: str = Field(pattern=ROLE_PATTERN)
    status: str | None = Field(default=None, pattern="^(ACTIVE|INACTIVE)$")


def require(identity: CurrentIdentity, permission: str, role: str | None = None) -> None:
    permissions = ROLE_PERMISSIONS.get(role or identity.role or "", frozenset())
    if permission not in permissions:
        raise HTTPException(403, detail={"code": "PERMISSION_DENIED", "message": "You do not have permission to perform this action."})


def org_payload(tenant: Tenant, membership: Membership) -> dict:
    return {"id": tenant.id, "name": tenant.name, "slug": tenant.slug, "status": tenant.status, "role": membership.role, "created_at": tenant.created_at.isoformat()}


def member_payload(membership: Membership) -> dict:
    return {"id": membership.user.id, "email": membership.user.email, "display_name": membership.user.display_name,
            "role": membership.role, "status": membership.status, "created_at": membership.created_at.isoformat()}


@router.get("")
def list_organisations(identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> dict:
    require(identity, "organisation.read")
    memberships = db.query(Membership).filter_by(user_id=identity.user_id, status="ACTIVE").all()
    return {"items": [org_payload(m.tenant, m) for m in memberships]}


@router.post("", status_code=201)
def create_organisation(body: OrganisationCreate, identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> dict:
    if not identity.authenticated or identity.user is None:
        raise HTTPException(401, detail={"code": "AUTHENTICATION_REQUIRED", "message": "Authentication is required."})
    name = body.name.strip()
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:100] or "organisation"
    if db.query(Tenant.id).filter_by(slug=slug).first(): slug = f"{slug}-{uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    tenant = Tenant(id=str(uuid4()), name=name, slug=slug, status="ACTIVE", created_at=now, updated_at=now)
    membership = Membership(id=str(uuid4()), user_id=identity.user_id, tenant_id=tenant.id, role="OWNER", status="ACTIVE", created_at=now, updated_at=now)
    db.add_all([tenant, membership]); db.flush()
    record_security_event(db, tenant.id, identity.user_id, "organisation_created", "SUCCESS", tenant.id)
    return org_payload(tenant, membership)


@router.get("/{organisation_id}")
def get_organisation(organisation_id: str, identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> dict:
    membership = db.query(Membership).filter_by(user_id=identity.user_id, tenant_id=organisation_id, status="ACTIVE").first()
    if membership is None: raise HTTPException(404, detail={"code": "ORGANISATION_NOT_FOUND", "message": "Organisation was not found."})
    require(identity, "organisation.read")
    return org_payload(membership.tenant, membership)


@router.patch("/{organisation_id}")
def update_organisation(organisation_id: str, body: OrganisationUpdate, identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> dict:
    membership = db.query(Membership).filter_by(user_id=identity.user_id, tenant_id=organisation_id, status="ACTIVE").first()
    if membership is None: raise HTTPException(404, detail={"code": "ORGANISATION_NOT_FOUND", "message": "Organisation was not found."})
    require(identity, "organisation.manage", membership.role)
    membership.tenant.name = body.name.strip(); membership.tenant.updated_at = datetime.now(timezone.utc)
    db.flush(); record_security_event(db, organisation_id, identity.user_id, "organisation_updated", "SUCCESS", organisation_id)
    return org_payload(membership.tenant, membership)


def management_membership(organisation_id: str, identity: CurrentIdentity, db: Session) -> Membership:
    membership = db.query(Membership).filter_by(user_id=identity.user_id, tenant_id=organisation_id, status="ACTIVE").first()
    if membership is None: raise HTTPException(404, detail={"code": "ORGANISATION_NOT_FOUND", "message": "Organisation was not found."})
    if membership.role not in {"OWNER", "ADMIN"}: raise HTTPException(403, detail={"code": "PERMISSION_DENIED", "message": "You do not have permission to manage members."})
    return membership


def lock_organisation(organisation_id: str, db: Session) -> None:
    tenant = db.query(Tenant).filter_by(id=organisation_id, status="ACTIVE").with_for_update().first()
    if tenant is None:
        raise HTTPException(404, detail={"code": "ORGANISATION_NOT_FOUND", "message": "Organisation was not found."})


@router.get("/{organisation_id}/members")
def list_members(organisation_id: str, identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> dict:
    membership = db.query(Membership).filter_by(user_id=identity.user_id, tenant_id=organisation_id, status="ACTIVE").first()
    if membership is None: raise HTTPException(404, detail={"code": "ORGANISATION_NOT_FOUND", "message": "Organisation was not found."})
    require(identity, "users.read", membership.role)
    rows = db.query(Membership).filter_by(tenant_id=organisation_id).order_by(Membership.created_at.asc()).all()
    return {"items": [member_payload(m) for m in rows]}


@router.post("/{organisation_id}/members", status_code=201)
def add_member(organisation_id: str, body: MemberCreate, identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> dict:
    actor_membership = management_membership(organisation_id, identity, db)
    email = body.email.strip().lower()
    user = db.query(User).filter_by(email=email, status="ACTIVE").first()
    if user is None: raise HTTPException(404, detail={"code": "USER_NOT_FOUND", "message": "An existing account is required before it can be added."})
    if body.role == "OWNER" and actor_membership.role != "OWNER": raise HTTPException(403, detail={"code": "PERMISSION_DENIED", "message": "Only an owner can assign the owner role."})
    membership = db.query(Membership).filter_by(user_id=user.id, tenant_id=organisation_id).first()
    if membership and membership.status == "ACTIVE": raise HTTPException(409, detail={"code": "MEMBERSHIP_EXISTS", "message": "This user already belongs to the organisation."})
    now = datetime.now(timezone.utc)
    if membership:
        membership.status = "ACTIVE"; membership.role = body.role; membership.updated_at = now
    else:
        membership = Membership(id=str(uuid4()), user_id=user.id, tenant_id=organisation_id, role=body.role, status="ACTIVE", created_at=now, updated_at=now); db.add(membership)
    db.flush(); record_security_event(db, organisation_id, identity.user_id, "member_added", "SUCCESS", user.id)
    return member_payload(membership)


@router.patch("/{organisation_id}/members/{user_id}")
def update_member(organisation_id: str, user_id: str, body: MemberUpdate, identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> dict:
    actor_membership = management_membership(organisation_id, identity, db)
    lock_organisation(organisation_id, db)
    target = db.query(Membership).filter_by(user_id=user_id, tenant_id=organisation_id).first()
    if target is None: raise HTTPException(404, detail={"code": "MEMBER_NOT_FOUND", "message": "Member was not found."})
    if target.role == "OWNER" and actor_membership.role != "OWNER":
        raise HTTPException(403, detail={"code": "PERMISSION_DENIED", "message": "Only an owner can change an owner's membership."})
    if body.role == "OWNER" and actor_membership.role != "OWNER": raise HTTPException(403, detail={"code": "PERMISSION_DENIED", "message": "Only an owner can assign the owner role."})
    removes_owner = target.role == "OWNER" and (body.role != "OWNER" or body.status == "INACTIVE")
    active_owners = db.query(Membership).filter_by(tenant_id=organisation_id, role="OWNER", status="ACTIVE").count()
    if removes_owner and active_owners <= 1: raise HTTPException(409, detail={"code": "FINAL_OWNER_REQUIRED", "message": "Transfer ownership before removing the final owner."})
    target.role = body.role
    if body.status: target.status = body.status
    target.updated_at = datetime.now(timezone.utc); db.flush()
    event_name = "member_removed" if target.status == "INACTIVE" else "member_role_changed"
    record_security_event(db, organisation_id, identity.user_id, event_name, "SUCCESS", user_id)
    return member_payload(target)


@router.delete("/{organisation_id}/members/{user_id}", status_code=204)
def remove_member(organisation_id: str, user_id: str, identity: CurrentIdentity = Depends(get_current_identity), db: Session = Depends(get_db)) -> Response:
    actor_membership = management_membership(organisation_id, identity, db)
    lock_organisation(organisation_id, db)
    target = db.query(Membership).filter_by(user_id=user_id, tenant_id=organisation_id, status="ACTIVE").first()
    if target is None: raise HTTPException(404, detail={"code": "MEMBER_NOT_FOUND", "message": "Member was not found."})
    if target.role == "OWNER" and actor_membership.role != "OWNER":
        raise HTTPException(403, detail={"code": "PERMISSION_DENIED", "message": "Only an owner can remove an owner."})
    owners = db.query(Membership).filter_by(tenant_id=organisation_id, role="OWNER", status="ACTIVE").count()
    if target.role == "OWNER" and owners <= 1: raise HTTPException(409, detail={"code": "FINAL_OWNER_REQUIRED", "message": "Transfer ownership before removing the final owner."})
    target.status = "INACTIVE"; target.updated_at = datetime.now(timezone.utc)
    db.flush(); record_security_event(db, organisation_id, identity.user_id, "member_removed", "SUCCESS", user_id)
    return Response(status_code=204)
