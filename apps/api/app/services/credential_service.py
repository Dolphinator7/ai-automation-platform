from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy.orm import Session

from app.actions.credentials import CredentialManagementProvider, CredentialProvider
from app.config import settings
from app.models import AuditEvent, Credential, CredentialUsage, IntegrationConnection


class CredentialEncryptionKeyUnavailable(RuntimeError):
    pass


class CredentialCiphertextInvalid(ValueError):
    pass


class CredentialUnavailable(LookupError):
    pass


class CredentialInUse(RuntimeError):
    pass


class CredentialCipher:
    def __init__(self, encryption_keys: list[str], encryption_key_version: str = "v1"):
        if not encryption_keys:
            raise CredentialEncryptionKeyUnavailable("CREDENTIAL_ENCRYPTION_KEY_UNAVAILABLE")
        try:
            self._fernet = MultiFernet([Fernet(key.encode("ascii")) for key in encryption_keys])
        except (ValueError, UnicodeEncodeError) as exc:
            raise CredentialEncryptionKeyUnavailable("CREDENTIAL_ENCRYPTION_KEY_INVALID") from exc
        if not encryption_key_version or len(encryption_key_version) > 32:
            raise CredentialEncryptionKeyUnavailable("CREDENTIAL_ENCRYPTION_KEY_VERSION_INVALID")
        self.encryption_key_version = encryption_key_version

    def encrypt(self, secret_material: dict[str, str]) -> str:
        envelope = {
            "encryption_key_version": self.encryption_key_version,
            "secret_material": secret_material,
        }
        serialized = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(serialized).decode("ascii")

    def decrypt(self, ciphertext: str, expected_key_version: str | None = None) -> dict[str, str]:
        try:
            decoded = json.loads(self._fernet.decrypt(ciphertext.encode("ascii")))
        except (InvalidToken, ValueError, UnicodeEncodeError, json.JSONDecodeError) as exc:
            raise CredentialCiphertextInvalid("CREDENTIAL_UNAVAILABLE") from exc
        if isinstance(decoded, dict) and "secret_material" in decoded:
            payload_version = decoded.get("encryption_key_version")
            if not isinstance(payload_version, str) or expected_key_version and payload_version != expected_key_version:
                raise CredentialCiphertextInvalid("CREDENTIAL_UNAVAILABLE")
            decoded = decoded["secret_material"]
        if not isinstance(decoded, dict) or any(not isinstance(key, str) or not isinstance(value, str) for key, value in decoded.items()):
            raise CredentialCiphertextInvalid("CREDENTIAL_UNAVAILABLE")
        return decoded

    def rewrap(self, ciphertext: str, expected_key_version: str | None = None) -> str:
        try:
            secret_material = self.decrypt(ciphertext, expected_key_version)
            return self.encrypt(secret_material)
        except (InvalidToken, ValueError, UnicodeEncodeError) as exc:
            raise CredentialCiphertextInvalid("CREDENTIAL_UNAVAILABLE") from exc


class CredentialService(CredentialProvider, CredentialManagementProvider):
    def __init__(self, db: Session, encryption_keys: list[str] | None = None):
        self.db = db
        self._encryption_keys = encryption_keys if encryption_keys is not None else settings.credential_encryption_keys
        self._cipher: CredentialCipher | None = None

    def _get_cipher(self) -> CredentialCipher:
        if self._cipher is None:
            self._cipher = CredentialCipher(self._encryption_keys, settings.credential_encryption_key_version)
        return self._cipher

    def create(
        self,
        *,
        tenant_id: str,
        name: str,
        provider: str,
        secret_material: dict[str, str],
        description: str | None = None,
        actor_id: str | None = None,
    ) -> Credential:
        credential = Credential(
            id=str(uuid4()),
            tenant_id=tenant_id,
            name=name.strip(),
            provider=provider.strip().upper(),
            description=description,
            secret_ciphertext=self._get_cipher().encrypt(secret_material),
            encryption_algorithm="FERNET",
            encryption_key_version=settings.credential_encryption_key_version,
            version=1,
            status="ACTIVE",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        self.db.add(credential)
        self._record_audit(
            tenant_id=tenant_id,
            actor_id=actor_id,
            event_type="credential_created",
            credential=credential,
        )
        self.db.commit()
        self.db.refresh(credential)
        return credential

    def list_metadata(self, *, tenant_id: str) -> list[Credential]:
        return (
            self.db.query(Credential)
            .filter_by(tenant_id=tenant_id)
            .order_by(Credential.created_at.desc())
            .all()
        )

    def get_metadata(self, *, tenant_id: str, credential_id: str) -> Credential:
        credential = self._get_for_tenant(tenant_id=tenant_id, credential_id=credential_id)
        if credential is None:
            raise CredentialUnavailable("CREDENTIAL_NOT_FOUND")
        return credential

    def update_metadata(
        self,
        *,
        tenant_id: str,
        credential_id: str,
        name: str | None = None,
        provider: str | None = None,
        description: str | None = None,
        update_description: bool = False,
        actor_id: str | None = None,
    ) -> Credential:
        credential = self._get_for_tenant(tenant_id=tenant_id, credential_id=credential_id, lock=True)
        if credential is None:
            raise CredentialUnavailable("CREDENTIAL_NOT_FOUND")
        if credential.status != "ACTIVE":
            raise CredentialUnavailable("CREDENTIAL_UNAVAILABLE")
        if name is not None:
            credential.name = name.strip()
        if provider is not None:
            credential.provider = provider.strip().upper()
        if update_description:
            credential.description = description
        credential.updated_at = datetime.now(timezone.utc)
        self._record_audit(
            tenant_id=tenant_id,
            actor_id=actor_id,
            event_type="credential_updated",
            credential=credential,
        )
        self.db.commit()
        self.db.refresh(credential)
        return credential

    def rotate(
        self,
        *,
        tenant_id: str,
        credential_id: str,
        secret_material: dict[str, str],
        actor_id: str | None = None,
    ) -> Credential:
        credential = self._get_for_tenant(tenant_id=tenant_id, credential_id=credential_id, lock=True)
        if credential is None:
            raise CredentialUnavailable("CREDENTIAL_NOT_FOUND")
        if credential.status != "ACTIVE":
            raise CredentialUnavailable("CREDENTIAL_UNAVAILABLE")
        credential.secret_ciphertext = self._get_cipher().encrypt(secret_material)
        credential.encryption_algorithm = "FERNET"
        credential.encryption_key_version = settings.credential_encryption_key_version
        credential.version += 1
        credential.updated_at = datetime.now(timezone.utc)
        self._record_audit(
            tenant_id=tenant_id,
            actor_id=actor_id,
            event_type="credential_rotated",
            credential=credential,
        )
        self.db.commit()
        self.db.refresh(credential)
        return credential

    def revoke(self, *, tenant_id: str, credential_id: str, actor_id: str | None = None) -> Credential:
        credential = self._get_for_tenant(tenant_id=tenant_id, credential_id=credential_id, lock=True)
        if credential is None:
            raise CredentialUnavailable("CREDENTIAL_NOT_FOUND")
        if credential.status != "REVOKED":
            credential.status = "REVOKED"
            credential.updated_at = datetime.now(timezone.utc)
            self._record_audit(
                tenant_id=tenant_id,
                actor_id=actor_id,
                event_type="credential_revoked",
                credential=credential,
            )
            self.db.commit()
            self.db.refresh(credential)
        return credential

    def delete(self, *, tenant_id: str, credential_id: str, actor_id: str | None = None) -> None:
        credential = self._get_for_tenant(tenant_id=tenant_id, credential_id=credential_id, lock=True)
        if credential is None:
            raise CredentialUnavailable("CREDENTIAL_NOT_FOUND")
        if self.db.query(IntegrationConnection.id).filter_by(tenant_id=tenant_id, credential_id=credential_id).first():
            raise CredentialInUse("CREDENTIAL_IN_USE")
        self._record_audit(
            tenant_id=tenant_id,
            actor_id=actor_id,
            event_type="credential_deleted",
            credential=credential,
        )
        self.db.delete(credential)
        self.db.commit()

    def resolve(self, *, tenant_id: str, credential_id: str) -> dict[str, str]:
        credential = self._get_for_tenant(tenant_id=tenant_id, credential_id=credential_id, lock=True)
        if credential is None or credential.status != "ACTIVE":
            raise CredentialUnavailable("CREDENTIAL_UNAVAILABLE")
        try:
            return self._get_cipher().decrypt(credential.secret_ciphertext, credential.encryption_key_version)
        except (CredentialEncryptionKeyUnavailable, CredentialCiphertextInvalid):
            raise CredentialUnavailable("CREDENTIAL_UNAVAILABLE") from None

    def record_usage(
        self,
        *,
        tenant_id: str,
        credential_id: str,
        execution_id: str,
        action_type: str,
    ) -> None:
        credential = self._get_for_tenant(tenant_id=tenant_id, credential_id=credential_id, lock=True)
        if credential is None or credential.status != "ACTIVE":
            raise CredentialUnavailable("CREDENTIAL_UNAVAILABLE")
        now = datetime.now(timezone.utc)
        credential.last_used_at = now
        self.db.add(
            CredentialUsage(
                id=str(uuid4()),
                tenant_id=tenant_id,
                credential_id=credential.id,
                execution_id=execution_id,
                action_type=action_type,
                used_at=now,
            )
        )
        self._record_audit(
            tenant_id=tenant_id,
            actor_id=None,
            event_type="credential_used",
            credential=credential,
        )
        self.db.flush()

    def list_usage(self, *, tenant_id: str, credential_id: str) -> list[CredentialUsage]:
        self.get_metadata(tenant_id=tenant_id, credential_id=credential_id)
        return (
            self.db.query(CredentialUsage)
            .filter_by(tenant_id=tenant_id, credential_id=credential_id)
            .order_by(CredentialUsage.used_at.desc())
            .all()
        )

    def rewrap_tenant_credentials(self, *, tenant_id: str) -> int:
        credentials = (
            self.db.query(Credential)
            .filter_by(tenant_id=tenant_id)
            .with_for_update()
            .all()
        )
        cipher = self._get_cipher()
        for credential in credentials:
            credential.secret_ciphertext = cipher.rewrap(credential.secret_ciphertext, credential.encryption_key_version)
            credential.encryption_algorithm = "FERNET"
            credential.encryption_key_version = settings.credential_encryption_key_version
            credential.updated_at = datetime.now(timezone.utc)
        self.db.commit()
        return len(credentials)

    def _get_for_tenant(self, *, tenant_id: str, credential_id: str, lock: bool = False) -> Credential | None:
        query = self.db.query(Credential).filter_by(id=credential_id, tenant_id=tenant_id)
        if lock:
            query = query.with_for_update()
        return query.one_or_none()

    def _record_audit(
        self,
        *,
        tenant_id: str,
        actor_id: str | None,
        event_type: str,
        credential: Credential,
    ) -> None:
        self.db.add(
            AuditEvent(
                id=str(uuid4()),
                tenant_id=tenant_id,
                actor_id=actor_id,
                event_type=event_type,
                entity_type="credential",
                entity_id=credential.id,
                event_metadata={"credential_id": credential.id, "provider": credential.provider, "version": credential.version},
                created_at=datetime.now(timezone.utc),
            )
        )

    @staticmethod
    def metadata(credential: Credential) -> dict[str, Any]:
        return {
            "id": credential.id,
            "tenant_id": credential.tenant_id,
            "name": credential.name,
            "provider": credential.provider,
            "description": credential.description,
            "encryption_algorithm": credential.encryption_algorithm,
            "encryption_key_version": credential.encryption_key_version,
            "version": credential.version,
            "status": credential.status,
            "created_at": credential.created_at.isoformat() if credential.created_at else None,
            "updated_at": credential.updated_at.isoformat() if credential.updated_at else None,
            "last_used_at": credential.last_used_at.isoformat() if credential.last_used_at else None,
        }
