from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx

from app.ai.base import AIProviderError
from app.ai.contracts import ProviderStructuredResponse, StructuredAIRequest

MAX_PROVIDER_RESPONSE_BYTES = 128_000


class OpenAICompatibleProvider:
    """Chat Completions JSON-object adapter; endpoint and API key are server config only."""

    name = "OPENAI"
    version = "chat-completions-v1"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        transport: httpx.BaseTransport | None = None,
    ):
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        parsed = urlsplit(self.base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("AI_PROVIDER_ENDPOINT_INVALID")
        self.transport = transport

    def generate_structured(self, request: StructuredAIRequest) -> ProviderStructuredResponse:
        if not self.api_key:
            raise AIProviderError("AI_PROVIDER_NOT_CONFIGURED")
        try:
            with httpx.Client(timeout=request.timeout_seconds, transport=self.transport, follow_redirects=False, trust_env=False) as client:
                with client.stream(
                    "POST",
                    f"{self.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}", "X-Client-Request-Id": request.correlation_id},
                    json={
                        "model": request.model,
                        "messages": [
                            {"role": "system", "content": request.system_instruction + "\nReturn one JSON object that conforms to this JSON Schema:\n" + json.dumps(request.response_schema, separators=(",", ":"))},
                            {"role": "user", "content": request.user_input},
                        ],
                        "response_format": {"type": "json_object"},
                        "max_tokens": request.max_output_tokens,
                    },
                ) as response:
                    if response.status_code in {408, 425, 429} or response.status_code >= 500:
                        raise AIProviderError("AI_PROVIDER_UNAVAILABLE", retryable=True)
                    if response.status_code >= 400:
                        raise AIProviderError("AI_PROVIDER_REJECTED", retryable=False)
                    content_length = response.headers.get("content-length")
                    if content_length and content_length.isdigit() and int(content_length) > MAX_PROVIDER_RESPONSE_BYTES:
                        raise AIProviderError("AI_OUTPUT_TOO_LARGE")
                    response_body = bytearray()
                    for chunk in response.iter_bytes():
                        if len(chunk) > MAX_PROVIDER_RESPONSE_BYTES - len(response_body):
                            raise AIProviderError("AI_OUTPUT_TOO_LARGE")
                        response_body.extend(chunk)
        except httpx.TimeoutException as exc:
            raise AIProviderError("AI_PROVIDER_TIMEOUT", retryable=True) from exc
        except httpx.RequestError as exc:
            raise AIProviderError("AI_PROVIDER_UNAVAILABLE", retryable=True) from exc
        try:
            body = json.loads(response_body)
            content = body["choices"][0]["message"]["content"]
            model = body.get("model", request.model)
            usage = body.get("usage") or {}
            if not isinstance(content, str) or not isinstance(model, str):
                raise ValueError
            return ProviderStructuredResponse(
                content=content,
                model=model,
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            )
        except (ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
            raise AIProviderError("AI_PROVIDER_RESPONSE_INVALID") from exc
