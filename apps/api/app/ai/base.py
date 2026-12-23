from __future__ import annotations

from typing import Protocol

from app.ai.contracts import ProviderStructuredResponse, StructuredAIRequest


class AIProvider(Protocol):
    name: str
    version: str

    def generate_structured(self, request: StructuredAIRequest) -> ProviderStructuredResponse: ...


class AIProviderError(RuntimeError):
    def __init__(
        self,
        code: str = "AI_PROVIDER_FAILED",
        *,
        retryable: bool = False,
        provider: str | None = None,
        model: str | None = None,
        provider_version: str | None = None,
        latency_ms: int | None = None,
        attempts: int | None = None,
    ):
        self.code = code
        self.retryable = retryable
        self.provider = provider
        self.model = model
        self.provider_version = provider_version
        self.latency_ms = latency_ms
        self.attempts = attempts
        super().__init__(code)
