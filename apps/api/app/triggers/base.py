from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class TriggerEvent:
    trigger_type: str
    payload: Any
    correlation_id: str
    provider: str | None = None


class TriggerRegistry:
    """Normalizes trigger sources before they enter the shared execution submission path."""

    SUPPORTED = frozenset({"webhook", "manual", "schedule"})

    def normalize(self, trigger_type: str, payload: Any, correlation_id: str, *, provider: str | None = None) -> TriggerEvent:
        normalized = trigger_type.strip().lower()
        if normalized not in self.SUPPORTED:
            raise ValueError("TRIGGER_TYPE_UNSUPPORTED")
        return TriggerEvent(normalized, payload, correlation_id, provider.upper() if provider else None)


class WebhookSignatureVerifier(Protocol):
    def verify(self, *, tenant_id: str, configuration: dict[str, Any], raw_body: bytes, headers: Any) -> bool:
        ...
