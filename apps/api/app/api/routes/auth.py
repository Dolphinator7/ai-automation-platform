from __future__ import annotations

import re
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.identity import ROLE_PERMISSIONS, issue_session, legacy_identity_headers_allowed, record_security_event, session_token_hash
from app.authentication.providers import local_identity_provider
from app.models import AuthSession, Membership, Tenant, User
from app.rate_limiter import rate_limit_dependency

router = APIRouter(prefix="/auth", tags=["authentication"])

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)
    display_name: str = Field(min_length=1, max_length=255)
    organisation_name: str = Field(min_length=2, max_length=255)

class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


def set_session_cookies(response: Response, token: str) -> None:
    response.set_cookie("atlas_session", token, httponly=True, secure=settings.session_cookie_secure,
                        samesite="lax", max_age=settings.session_ttl_hours * 3600, path="/")
    import secrets
    response.set_cookie("atlas_csrf", secrets.token_urlsafe(24), httponly=False, secure=settings.session_cookie_secure,
                        samesite="lax", max_age=settings.session_ttl_hours * 3600, path="/")


def safe_email(value: str) -> str:
    return value.strip().lower()


def valid_password(value: str) -> bool:
    return len(value) >= 12 and any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value)


@router.post("/register", status_code=201)
def register(
    body: RegisterRequest,
    response: Response,
    _rate_limit: None = Depends(rate_limit_dependency("auth_register")),
    db: Session = Depends(get_db),
) -> dict:
    if not settings.registration_enabled:
        raise HTTPException(403, detail={"code": "REGISTRATION_DISABLED", "message": "Registration is unavailable."})
    email = safe_email(str(body.email))
    if db.query(User.id).filter(User.email == email).first():
        raise HTTPException(409, detail={"code": "ACCOUNT_UNAVAILABLE", "message": "An account with these details cannot be created."})
    if not valid_password(body.password):
        raise HTTPException(422, detail={"code": "PASSWORD_POLICY_FAILED", "message": "Use at least 12 characters with upper-case, lower-case, and numeric characters."})
    slug_base = re.sub(r"[^a-z0-9]+", "-", body.organisation_name.strip().lower()).strip("-")[:100] or "organisation"
    slug = slug_base
    if db.query(Tenant.id).filter_by(slug=slug).first():
        slug = f"{slug_base}-{uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    tenant = Tenant(id=str(uuid4()), name=body.organisation_name.strip(), slug=slug, status="ACTIVE", created_at=now, updated_at=now)
    user = User(id=str(uuid4()), tenant_id=tenant.id, email=email, display_name=body.display_name.strip(), role="OWNER", status="ACTIVE", password_hash=local_identity_provider.password_hash(body.password), identity_provider=local_identity_provider.name, created_at=now, updated_at=now)
    membership = Membership(id=str(uuid4()), user_id=user.id, tenant_id=tenant.id, role="OWNER", status="ACTIVE", created_at=now, updated_at=now)
    db.add_all([tenant, user, membership])
    db.flush()
    record_security_event(db, tenant.id, user.id, "organisation_created", "SUCCESS", tenant.id)
    record_security_event(db, tenant.id, user.id, "login_success", "SUCCESS", user.id)
    token, expires = issue_session(db, user)
    set_session_cookies(response, token)
    return {"user": {"id": user.id, "email": user.email, "display_name": user.display_name},
            "organisation": {"id": tenant.id, "name": tenant.name, "slug": tenant.slug}, "role": "OWNER", "expires_at": expires.isoformat()}


@router.post("/login")
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    _rate_limit: None = Depends(rate_limit_dependency("auth_login")),
    db: Session = Depends(get_db),
) -> dict:
    user = local_identity_provider.authenticate(db, safe_email(str(body.email)), body.password)
    if user is None:
        raise HTTPException(401, detail={"code": "AUTHENTICATION_FAILED", "message": "Email or password is incorrect."})
    memberships = db.query(Membership).filter_by(user_id=user.id, status="ACTIVE").all()
    if not memberships:
        raise HTTPException(403, detail={"code": "ORGANISATION_ACCESS_DENIED", "message": "Organisation access is unavailable."})
    tenant = db.query(Tenant).filter_by(id=memberships[0].tenant_id, status="ACTIVE").first()
    record_security_event(db, memberships[0].tenant_id, user.id, "login_success", "SUCCESS", user.id)
    previous_token = request.cookies.get("atlas_session")
    if previous_token:
        previous_session = db.query(AuthSession).filter_by(
            token_hash=session_token_hash(previous_token), revoked_at=None
        ).first()
        if previous_session is not None:
            previous_session.revoked_at = datetime.now(timezone.utc)
    token, expires = issue_session(db, user)
    set_session_cookies(response, token)
    return {"user": {"id": user.id, "email": user.email, "display_name": user.display_name},
            "organisation": ({"id": tenant.id, "name": tenant.name, "slug": tenant.slug} if tenant else None),
            "organisations": [{"id": m.tenant_id, "name": m.tenant.name, "role": m.role} for m in memberships], "expires_at": expires.isoformat()}


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    response: Response,
    _rate_limit: None = Depends(rate_limit_dependency("auth_session")),
    db: Session = Depends(get_db),
) -> Response:
    token = request.cookies.get("atlas_session")
    if token:
        session = db.query(AuthSession).filter_by(token_hash=session_token_hash(token), revoked_at=None).first()
        if session:
            session.revoked_at = datetime.now(timezone.utc)
            user = db.query(User).filter_by(id=session.user_id).first()
            if user:
                record_security_event(db, user.tenant_id, user.id, "logout", "SUCCESS", user.id)
            else:
                db.commit()
    response.delete_cookie("atlas_session", path="/")
    response.delete_cookie("atlas_csrf", path="/")
    response.status_code = 204
    return response


@router.get("/me")
def me(
    request: Request,
    _rate_limit: None = Depends(rate_limit_dependency("auth_session", authenticated=True)),
    db: Session = Depends(get_db),
) -> dict:
    if not legacy_identity_headers_allowed() and (request.headers.get("X-Tenant-ID") or request.headers.get("X-Actor-ID")):
        raise HTTPException(403, detail={"code": "UNTRUSTED_IDENTITY_HEADER", "message": "Client identity headers are not accepted."})
    token = request.cookies.get("atlas_session")
    if not token:
        raise HTTPException(401, detail={"code": "AUTHENTICATION_REQUIRED", "message": "Authentication is required."})
    from app.identity import session_token_hash
    from app.models import AuthSession
    session = db.query(AuthSession).filter_by(token_hash=session_token_hash(token), revoked_at=None).first()
    now = datetime.now(timezone.utc)
    if session is None or (session.expires_at.replace(tzinfo=timezone.utc) if session.expires_at.tzinfo is None else session.expires_at) <= now:
        raise HTTPException(401, detail={"code": "SESSION_INVALID", "message": "Authentication is required."})
    user = db.query(User).filter_by(id=session.user_id, status="ACTIVE").first()
    if user is None:
        raise HTTPException(401, detail={"code": "SESSION_INVALID", "message": "Authentication is required."})
    memberships = (
        db.query(Membership)
        .join(Tenant)
        .filter(Membership.user_id == user.id, Membership.status == "ACTIVE", Tenant.status == "ACTIVE")
        .all()
    )
    selected_id = request.headers.get("X-Organisation-ID")
    selected = next((m for m in memberships if m.tenant_id == selected_id), None) if selected_id else (memberships[0] if len(memberships) == 1 else None)
    return {"user": {"id": user.id, "email": user.email, "display_name": user.display_name},
            "organisation": ({"id": selected.tenant.id, "name": selected.tenant.name, "slug": selected.tenant.slug} if selected else None),
            "role": selected.role if selected else None,
            "permissions": sorted(ROLE_PERMISSIONS.get(selected.role, ())) if selected else [],
            "organisations": [{"id": m.tenant_id, "name": m.tenant.name, "role": m.role} for m in memberships]}
