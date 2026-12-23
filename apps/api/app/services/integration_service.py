from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.integrations.base import IntegrationRegistry, UnknownIntegrationProvider
from app.integrations.defaults import create_default_integration_registry
from app.integrations.slack import IntegrationProviderError
from app.models import AuditEvent, Credential, IntegrationConnection
from app.services.credential_service import CredentialService, CredentialUnavailable

_SECRET_FIELD = re.compile(r"(?:secret|token|password|authorization|api[-_]?key|access[-_]?key)", re.IGNORECASE)


class IntegrationConnectionUnavailable(LookupError):
    pass


class IntegrationConfigurationInvalid(ValueError):
    pass


class IntegrationService:
    def __init__(self, db: Session, registry: IntegrationRegistry | None = None):
        self.db = db
        self.registry = registry or create_default_integration_registry()

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "provider": entry.provider,
                "name": entry.name,
                "description": entry.description,
                "capabilities": list(entry.capabilities),
                "available": entry.available,
                "version": entry.version,
                "authentication_type": entry.authentication_type,
            }
            for entry in self.registry.catalog()
        ]

    def list_connections(self, *, tenant_id: str) -> list[IntegrationConnection]:
        return (
            self.db.query(IntegrationConnection)
            .filter_by(tenant_id=tenant_id)
            .order_by(IntegrationConnection.created_at.desc())
            .all()
        )

    def get(self, *, tenant_id: str, connection_id: str) -> IntegrationConnection:
        connection = self._get_for_tenant(tenant_id, connection_id)
        if connection is None:
            raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE")
        return connection

    def create(
        self,
        *,
        tenant_id: str,
        provider: str,
        name: str,
        credential_id: str,
        configuration: dict[str, Any] | None = None,
        correlation_id: str | None = None,
        actor_id: str | None = None,
    ) -> IntegrationConnection:
        integration = self._provider(provider)
        if not integration.catalog.available:
            raise IntegrationConnectionUnavailable("INTEGRATION_NOT_AVAILABLE")
        safe_configuration = self._validate_configuration(configuration or {})
        credential = (
            self.db.query(Credential)
            .filter_by(id=credential_id, tenant_id=tenant_id, status="ACTIVE")
            .one_or_none()
        )
        if credential is None:
            raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE")
        connection = IntegrationConnection(
            id=str(uuid4()),
            tenant_id=tenant_id,
            provider=integration.catalog.provider,
            name=name.strip(),
            credential_id=credential.id,
            status="ACTIVE",
            configuration=safe_configuration,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        self.db.add(connection)
        self._audit(connection, "integration_created", actor_id, correlation_id)
        self.db.commit()
        self.db.refresh(connection)
        return connection

    def update(
        self,
        *,
        tenant_id: str,
        connection_id: str,
        name: str | None = None,
        credential_id: str | None = None,
        configuration: dict[str, Any] | None = None,
        update_configuration: bool = False,
        correlation_id: str | None = None,
        actor_id: str | None = None,
    ) -> IntegrationConnection:
        connection = self._required(tenant_id, connection_id, lock=True)
        if name is not None:
            connection.name = name.strip()
        if credential_id is not None:
            credential = (
                self.db.query(Credential)
                .filter_by(id=credential_id, tenant_id=tenant_id, status="ACTIVE")
                .one_or_none()
            )
            if credential is None:
                raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE")
            connection.credential_id = credential.id
        if update_configuration:
            connection.configuration = self._validate_configuration(configuration or {})
        connection.updated_at = datetime.now(timezone.utc)
        self._audit(connection, "integration_updated", actor_id, correlation_id)
        self.db.commit()
        self.db.refresh(connection)
        return connection

    def test(self, *, tenant_id: str, connection_id: str, correlation_id: str | None = None) -> IntegrationConnection:
        connection = self._required(tenant_id, connection_id, lock=True)
        now = datetime.now(timezone.utc)
        try:
            provider = self._provider(connection.provider)
            if not provider.catalog.available:
                raise IntegrationConnectionUnavailable("INTEGRATION_NOT_AVAILABLE")
            credentials = self._resolve_connection_credentials(connection, allow_disabled=True)
            provider.test_connection(credentials, connection.configuration or {})
            connection.last_error = None
            if connection.status == "ERROR":
                connection.status = "ACTIVE"
            event_type = "integration_tested"
        except Exception as exc:
            code = exc.code if isinstance(exc, IntegrationProviderError) else "INTEGRATION_CONNECTION_UNAVAILABLE"
            connection.last_error = code[:64]
            if code in {"CREDENTIAL_UNAVAILABLE", "INTEGRATION_CONNECTION_UNAVAILABLE"}:
                connection.status = "REAUTH_REQUIRED"
            elif connection.status != "DISABLED":
                connection.status = "ERROR"
            event_type = "integration_error"
        connection.last_checked_at = now
        connection.updated_at = now
        self._audit(connection, event_type, None, correlation_id, metadata={"last_error": connection.last_error})
        self.db.commit()
        self.db.refresh(connection)
        return connection

    def enable(self, *, tenant_id: str, connection_id: str, correlation_id: str | None = None) -> IntegrationConnection:
        connection = self._required(tenant_id, connection_id, lock=True)
        self._resolve_connection_credentials(connection, allow_disabled=True)
        connection.status = "ACTIVE"
        connection.last_error = None
        connection.updated_at = datetime.now(timezone.utc)
        self._audit(connection, "integration_enabled", None, correlation_id)
        self.db.commit()
        self.db.refresh(connection)
        return connection

    def disable(self, *, tenant_id: str, connection_id: str, correlation_id: str | None = None) -> IntegrationConnection:
        connection = self._required(tenant_id, connection_id, lock=True)
        connection.status = "DISABLED"
        connection.updated_at = datetime.now(timezone.utc)
        self._audit(connection, "integration_disabled", None, correlation_id)
        self.db.commit()
        self.db.refresh(connection)
        return connection

    def delete(self, *, tenant_id: str, connection_id: str, correlation_id: str | None = None) -> None:
        connection = self._required(tenant_id, connection_id, lock=True)
        self._audit(connection, "integration_deleted", None, correlation_id)
        self.db.delete(connection)
        self.db.commit()

    def resolve_credentials(self, *, tenant_id: str, connection_id: str, provider: str) -> dict[str, str]:
        connection = self._get_for_tenant(tenant_id, connection_id)
        if connection is None or connection.provider != provider.upper() or connection.status != "ACTIVE":
            raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE")
        return self._resolve_connection_credentials(connection)

    def record_usage(self, *, tenant_id: str, connection_id: str, execution_id: str, action_type: str) -> None:
        connection = self._get_for_tenant(tenant_id, connection_id)
        if connection is None or connection.status != "ACTIVE":
            raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE")
        CredentialService(self.db).record_usage(
            tenant_id=tenant_id,
            credential_id=connection.credential_id,
            execution_id=execution_id,
            action_type=action_type,
        )

    def _resolve_connection_credentials(self, connection: IntegrationConnection, *, allow_disabled: bool = False) -> dict[str, str]:
        if not allow_disabled and connection.status != "ACTIVE":
            raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE")
        try:
            return CredentialService(self.db).resolve(tenant_id=connection.tenant_id, credential_id=connection.credential_id)
        except CredentialUnavailable as exc:
            raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE") from exc

    def _provider(self, provider: str):
        try:
            return self.registry.get(provider)
        except UnknownIntegrationProvider as exc:
            raise IntegrationConnectionUnavailable("INTEGRATION_PROVIDER_UNKNOWN") from exc

    def _required(self, tenant_id: str, connection_id: str, *, lock: bool = False) -> IntegrationConnection:
        connection = self._get_for_tenant(tenant_id, connection_id, lock=lock)
        if connection is None:
            raise IntegrationConnectionUnavailable("INTEGRATION_CONNECTION_UNAVAILABLE")
        return connection

    def _get_for_tenant(self, tenant_id: str, connection_id: str, *, lock: bool = False) -> IntegrationConnection | None:
        query = self.db.query(IntegrationConnection).filter_by(id=connection_id, tenant_id=tenant_id)
        if lock:
            query = query.with_for_update()
        return query.one_or_none()

    @staticmethod
    def _validate_configuration(configuration: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(configuration, dict):
            raise IntegrationConfigurationInvalid("INTEGRATION_CONFIGURATION_INVALID")
        def scan(value: Any) -> bool:
            if isinstance(value, dict):
                return any(_SECRET_FIELD.search(str(key)) or scan(item) for key, item in value.items())
            if isinstance(value, list):
                return any(scan(item) for item in value)
            return False
        if scan(configuration):
            raise IntegrationConfigurationInvalid("INTEGRATION_CONFIGURATION_SECRET_FORBIDDEN")
        return configuration

    def _audit(
        self,
        connection: IntegrationConnection,
        event_type: str,
        actor_id: str | None,
        correlation_id: str | None,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        event_metadata = {
            "integration_id": connection.id,
            "provider": connection.provider,
            "status": connection.status,
            "correlation_id": correlation_id,
        }
        event_metadata.update(metadata or {})
        self.db.add(AuditEvent(
            id=str(uuid4()), tenant_id=connection.tenant_id, actor_id=actor_id,
            event_type=event_type, entity_type="integration", entity_id=connection.id,
            event_metadata=event_metadata, created_at=datetime.now(timezone.utc),
        ))

    @staticmethod
    def metadata(connection: IntegrationConnection) -> dict[str, Any]:
        health = "HEALTHY" if connection.status == "ACTIVE" and connection.last_checked_at and not connection.last_error else (
            "UNKNOWN" if connection.status == "ACTIVE" else connection.status
        )
        return {
            "id": connection.id,
            "tenant_id": connection.tenant_id,
            "provider": connection.provider,
            "name": connection.name,
            "credential_id": connection.credential_id,
            "status": connection.status,
            "health": {"status": health, "last_checked_at": connection.last_checked_at.isoformat() if connection.last_checked_at else None, "last_error": connection.last_error},
            "configuration": connection.configuration or {},
            "created_at": connection.created_at.isoformat() if connection.created_at else None,
            "updated_at": connection.updated_at.isoformat() if connection.updated_at else None,
        }
