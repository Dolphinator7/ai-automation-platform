from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.models import Credential


class CredentialProvider(Protocol):
    def resolve(self, *, tenant_id: str, credential_id: str) -> dict[str, str]: ...

    def record_usage(
        self,
        *,
        tenant_id: str,
        credential_id: str,
        execution_id: str,
        action_type: str,
    ) -> None: ...


class CredentialManagementProvider(Protocol):
    def create(
        self,
        *,
        tenant_id: str,
        name: str,
        provider: str,
        secret_material: dict[str, str],
        description: str | None = None,
        actor_id: str | None = None,
    ) -> Credential: ...

    def list_metadata(self, *, tenant_id: str) -> list[Credential]: ...

    def get_metadata(self, *, tenant_id: str, credential_id: str) -> Credential: ...

    def update_metadata(self, *, tenant_id: str, credential_id: str, **metadata: object) -> Credential: ...

    def rotate(self, *, tenant_id: str, credential_id: str, secret_material: dict[str, str], actor_id: str | None = None) -> Credential: ...

    def revoke(self, *, tenant_id: str, credential_id: str, actor_id: str | None = None) -> Credential: ...

    def delete(self, *, tenant_id: str, credential_id: str, actor_id: str | None = None) -> None: ...


class UnconfiguredCredentialProvider:
    def resolve(self, *, tenant_id: str, credential_id: str) -> dict[str, str]:
        raise LookupError("CREDENTIAL_UNAVAILABLE")
