from __future__ import annotations

import secrets
from typing import Protocol
from sqlalchemy.orm import Session
from app.identity import hash_password, verify_password
from app.models import User

_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


class IdentityProvider(Protocol):
    """Provider-neutral contract for local or future enterprise identity adapters."""
    name: str
    def authenticate(self, db: Session, email: str, password: str) -> User | None: ...
    def password_hash(self, password: str) -> str: ...

class LocalPasswordProvider:
    name = "local"
    def authenticate(self, db: Session, email: str, password: str) -> User | None:
        user = db.query(User).filter_by(email=email, identity_provider=self.name).first()
        password_hash = user.password_hash if user and user.password_hash else _DUMMY_PASSWORD_HASH
        password_matches = verify_password(password, password_hash)
        return user if user and user.status == "ACTIVE" and password_matches else None
    def password_hash(self, password: str) -> str:
        return hash_password(password)

local_identity_provider = LocalPasswordProvider()
