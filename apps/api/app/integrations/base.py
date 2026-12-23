from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class IntegrationCatalogEntry:
    provider: str
    name: str
    description: str
    capabilities: tuple[str, ...]
    available: bool
    version: str
    authentication_type: str = "credential"


class IntegrationProvider(Protocol):
    catalog: IntegrationCatalogEntry

    def test_connection(self, credentials: dict[str, str], configuration: dict[str, Any]) -> None: ...

    def normalize_event(self, event: dict[str, Any]) -> dict[str, Any]: ...


class UnknownIntegrationProvider(LookupError):
    pass


class IntegrationRegistry:
    def __init__(self, providers: list[IntegrationProvider]):
        self._providers: dict[str, IntegrationProvider] = {}
        for provider in providers:
            self.register(provider)

    def register(self, provider: IntegrationProvider) -> None:
        key = provider.catalog.provider.strip().upper()
        if not key or key in self._providers:
            raise ValueError("INTEGRATION_PROVIDER_INVALID")
        self._providers[key] = provider

    def get(self, provider: str) -> IntegrationProvider:
        try:
            return self._providers[provider.strip().upper()]
        except (KeyError, AttributeError) as exc:
            raise UnknownIntegrationProvider("INTEGRATION_PROVIDER_UNKNOWN") from exc

    def catalog(self) -> list[IntegrationCatalogEntry]:
        return sorted((item.catalog for item in self._providers.values()), key=lambda item: item.name)
