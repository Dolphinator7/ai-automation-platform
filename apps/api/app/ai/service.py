from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from app.ai.base import AIProviderError
from app.ai.contracts import ProviderStructuredResponse, StructuredAIRequest, StructuredAIResult
from app.ai.registry import AIProviderRegistry, UnknownAIProvider

MAX_AI_OUTPUT_BYTES = 32_000


class AIService:
    def __init__(
        self,
        registry: AIProviderRegistry,
        *,
        provider_name: str,
        model: str,
        timeout_seconds: float = 20.0,
        max_retries: int = 1,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not 0 < timeout_seconds <= 60:
            raise ValueError("AI_TIMEOUT_INVALID")
        if not 0 <= max_retries <= 3:
            raise ValueError("AI_RETRY_LIMIT_INVALID")
        self.registry = registry
        self.provider_name = provider_name.strip().upper()
        self.model = model.strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.sleeper = sleeper
        self.clock = clock

    def invoke(self, *, system_instruction: str, user_input: str, response_schema: dict[str, Any], correlation_id: str, max_output_tokens: int = 1_000) -> StructuredAIResult:
        try:
            provider = self.registry.get(self.provider_name)
        except UnknownAIProvider as exc:
            raise AIProviderError("AI_PROVIDER_UNKNOWN") from exc
        request = StructuredAIRequest(
            model=self.model,
            system_instruction=system_instruction,
            user_input=user_input,
            response_schema=response_schema,
            correlation_id=correlation_id,
            max_output_tokens=max_output_tokens,
            timeout_seconds=self.timeout_seconds,
        )
        started = self.clock()
        attempts = 0
        while True:
            attempts += 1
            try:
                provider_response: ProviderStructuredResponse = provider.generate_structured(request)
                if len(provider_response.content.encode("utf-8")) > MAX_AI_OUTPUT_BYTES:
                    raise AIProviderError("AI_OUTPUT_TOO_LARGE")
                try:
                    data = json.loads(provider_response.content)
                except (TypeError, json.JSONDecodeError) as exc:
                    raise AIProviderError("AI_OUTPUT_INVALID") from exc
                if not isinstance(data, dict):
                    raise AIProviderError("AI_OUTPUT_INVALID")
                return StructuredAIResult(
                    data=data,
                    provider=provider.name.upper(),
                    model=provider_response.model,
                    provider_version=provider.version,
                    input_tokens=provider_response.input_tokens,
                    output_tokens=provider_response.output_tokens,
                    latency_ms=max(0, int((self.clock() - started) * 1000)),
                    attempts=attempts,
                )
            except AIProviderError as exc:
                if not exc.retryable or attempts > self.max_retries:
                    raise self._with_metadata(exc, provider.name, provider.version, attempts, started) from exc
                self.sleeper(min(0.25 * (2 ** (attempts - 1)), 2.0))
            except TimeoutError as exc:
                if attempts > self.max_retries:
                    raise self._with_metadata(AIProviderError("AI_PROVIDER_TIMEOUT"), provider.name, provider.version, attempts, started) from exc
                self.sleeper(min(0.25 * (2 ** (attempts - 1)), 2.0))
            except Exception as exc:
                raise self._with_metadata(AIProviderError("AI_PROVIDER_FAILED"), provider.name, provider.version, attempts, started) from exc

    def _with_metadata(self, error: AIProviderError, provider: str, version: str, attempts: int, started: float) -> AIProviderError:
        return AIProviderError(
            error.code,
            retryable=error.retryable,
            provider=provider.upper(),
            model=self.model,
            provider_version=version,
            latency_ms=max(0, int((self.clock() - started) * 1000)),
            attempts=attempts,
        )
