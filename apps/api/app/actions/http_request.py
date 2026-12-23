from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
from typing import Any, Callable, Iterable, Literal
from urllib.parse import urlsplit

import httpcore
import httpx
from httpcore._backends.base import NetworkBackend, NetworkStream, SOCKET_OPTION
from httpcore._backends.sync import SyncBackend
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.actions.base import ActionContext, ActionError, ActionResult
from app.actions.credentials import CredentialProvider, UnconfiguredCredentialProvider

MAX_REQUEST_BODY_BYTES = 1_000_000
DEFAULT_MAX_RESPONSE_BYTES = 65_536
MAX_TIMEOUT_SECONDS = 30.0
MAX_RETRIES = 3
SENSITIVE_HEADER_NAMES = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
}
INTERNAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home", ".lan", ".test", ".invalid")


class HttpRequestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict, max_length=50)
    query_params: dict[str, str | int | float | bool] = Field(default_factory=dict, max_length=100)
    json_body: Any = None
    timeout_seconds: float = Field(default=10.0, gt=0, le=MAX_TIMEOUT_SECONDS)
    retry_count: int = Field(default=0, ge=0, le=MAX_RETRIES)
    credential_id: str | None = Field(default=None, min_length=1, max_length=120)

    @field_validator("headers")
    @classmethod
    def reject_inline_secret_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        sensitive_name = re.compile(r"(?:authorization|cookie|api[-_]?key|token|secret|password)", re.IGNORECASE)
        if any(sensitive_name.search(name) for name in headers):
            raise ValueError("Sensitive headers must be supplied through a credential reference.")
        if any(len(name) > 128 or len(value) > 8192 for name, value in headers.items()):
            raise ValueError("HTTP header name or value exceeds its allowed size.")
        return headers


class HttpRequestOutput(BaseModel):
    status_code: int
    body: Any


class URLPolicyError(ValueError):
    def __init__(self, code: str = "HTTP_URL_BLOCKED"):
        self.code = code
        super().__init__(code)


def resolve_host_addresses(host: str) -> list[str]:
    try:
        return list({item[4][0] for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})
    except OSError as exc:
        raise URLPolicyError("HTTP_HOST_RESOLUTION_FAILED") from exc


def _resolve_target_addresses(
    url: str,
    resolver: Callable[[str], list[str]],
) -> tuple[str, list[str]]:
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise URLPolicyError() from exc

    if parsed.scheme.lower() not in {"http", "https"} or not hostname or parsed.username or parsed.password:
        raise URLPolicyError()
    if port is not None and not 1 <= port <= 65535:
        raise URLPolicyError()

    normalized_host = hostname.rstrip(".").lower()
    if (
        normalized_host == "localhost"
        or normalized_host in {"0.0.0.0", "metadata.google.internal"}
        or normalized_host.endswith(INTERNAL_HOST_SUFFIXES)
        or "." not in normalized_host and not _is_ip_address(normalized_host)
    ):
        raise URLPolicyError()

    if _is_ip_address(normalized_host):
        addresses = [normalized_host]
    else:
        try:
            normalized_host = normalized_host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise URLPolicyError("HTTP_HOST_RESOLUTION_FAILED") from exc
        addresses = resolver(normalized_host)
    if not addresses:
        raise URLPolicyError("HTTP_HOST_RESOLUTION_FAILED")
    public_addresses: set[str] = set()
    for address in addresses:
        try:
            parsed_address = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError as exc:
            raise URLPolicyError("HTTP_HOST_RESOLUTION_FAILED") from exc
        if not parsed_address.is_global:
            raise URLPolicyError()
        public_addresses.add(parsed_address.compressed)
    return normalized_host, sorted(public_addresses)


def validate_target_url(url: str, resolver: Callable[[str], list[str]] = resolve_host_addresses) -> str:
    _resolve_target_addresses(url, resolver)
    return url


def _is_ip_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class _PinnedNetworkBackend(NetworkBackend):
    def __init__(self, hostname: str, addresses: list[str]) -> None:
        self.hostname = hostname
        self.addresses = addresses
        self.backend = SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> NetworkStream:
        if host.rstrip(".").lower() != self.hostname:
            raise httpcore.ConnectError("Connection host differs from the validated target.")
        last_error: Exception | None = None
        for address in self.addresses:
            try:
                return self.backend.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise httpcore.ConnectError("The validated target has no usable addresses.")

    def sleep(self, seconds: float) -> None:
        self.backend.sleep(seconds)


class _PinnedHTTPTransport(httpx.HTTPTransport):
    def __init__(self, hostname: str, addresses: list[str]) -> None:
        super().__init__(trust_env=False)
        # HTTPX does not expose httpcore's network backend through HTTPTransport.
        self._pool._network_backend = _PinnedNetworkBackend(hostname, addresses)


def safe_action_input_summary(action_input: HttpRequestInput) -> dict[str, Any]:
    try:
        parsed = urlsplit(action_input.url)
        origin = f"{parsed.scheme}://{parsed.hostname or ''}"
    except ValueError:
        origin = "[invalid-url]"
    return {
        "action_type": "HTTP_REQUEST",
        "method": action_input.method,
        "url_origin": origin,
        "header_names": sorted(action_input.headers),
        "query_param_names": sorted(action_input.query_params),
        "json_body_present": action_input.json_body is not None,
        "credential_id": action_input.credential_id,
        "timeout_seconds": action_input.timeout_seconds,
        "retry_count": action_input.retry_count,
    }


def redact_secret_values(value: Any, secret_values: set[str]) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            safe_key = _redact_text(key, secret_values) if isinstance(key, str) else key
            redacted[safe_key] = redact_secret_values(item, secret_values)
        return redacted
    if isinstance(value, list):
        return [redact_secret_values(item, secret_values) for item in value]
    if isinstance(value, str):
        return _redact_text(value, secret_values)
    return value


def _redact_text(value: str, secret_values: set[str]) -> str:
    redacted = value
    for secret in sorted(secret_values, key=len, reverse=True):
        if secret:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


class HttpRequestAction:
    type = "HTTP_REQUEST"
    version = "1"
    input_schema = HttpRequestInput
    output_schema = HttpRequestOutput

    def __init__(
        self,
        *,
        credential_provider: CredentialProvider | None = None,
        transport: httpx.BaseTransport | None = None,
        resolver: Callable[[str], list[str]] = resolve_host_addresses,
        sleeper: Callable[[float], None] = time.sleep,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ):
        self.credential_provider = credential_provider or UnconfiguredCredentialProvider()
        self.transport = transport
        self.resolver = resolver
        self.sleeper = sleeper
        self.max_response_bytes = max_response_bytes

    def execute(self, context: ActionContext, action_input: BaseModel) -> ActionResult:
        started = time.monotonic()
        try:
            request_data = HttpRequestInput.model_validate(action_input.model_dump())
        except (ValidationError, AttributeError, TypeError):
            return self._failure("ACTION_INPUT_INVALID", "HTTP request action input is invalid.", started)

        try:
            target_hostname, target_addresses = _resolve_target_addresses(request_data.url, self.resolver)
        except URLPolicyError as exc:
            return self._failure(exc.code, "The HTTP request target is not allowed.", started)

        try:
            request_body = json.dumps(request_data.json_body, separators=(",", ":")).encode() if request_data.json_body is not None else None
        except (TypeError, ValueError):
            return self._failure("HTTP_REQUEST_BODY_INVALID", "The request body must be valid JSON.", started)
        if request_body is not None and len(request_body) > MAX_REQUEST_BODY_BYTES:
            return self._failure("HTTP_REQUEST_TOO_LARGE", "The request body exceeds the allowed size.", started)

        headers = dict(request_data.headers)
        credential_secret_values: set[str] = set()
        if request_data.credential_id:
            try:
                credentials = self.credential_provider.resolve(
                    tenant_id=context.tenant_id,
                    credential_id=request_data.credential_id,
                )
                record_usage = getattr(self.credential_provider, "record_usage", None)
                if callable(record_usage):
                    record_usage(
                        tenant_id=context.tenant_id,
                        credential_id=request_data.credential_id,
                        execution_id=context.execution_id,
                        action_type=self.type,
                    )
                headers.update(credentials)
                for value in credentials.values():
                    if isinstance(value, str) and value:
                        credential_secret_values.add(value)
                        credential_secret_values.update(part for part in value.split() if part)
            except Exception:
                return self._failure("CREDENTIAL_UNAVAILABLE", "The referenced credential is unavailable.", started)

        deadline = started + request_data.timeout_seconds
        retries_made = 0
        last_error = ActionError("HTTP_REQUEST_FAILED", "The HTTP request failed.")
        status_code: int | None = None

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return self._failure(
                    "HTTP_REQUEST_TIMEOUT",
                    "The HTTP request exceeded its total timeout.",
                    started,
                    retry_count=retries_made,
                )
            timeout = httpx.Timeout(
                connect=min(5.0, remaining),
                read=min(15.0, remaining),
                write=min(15.0, remaining),
                pool=min(5.0, remaining),
            )
            try:
                transport = (
                    self.transport
                    if self.transport is not None
                    else _PinnedHTTPTransport(target_hostname, target_addresses)
                )
                with httpx.Client(
                    transport=transport,
                    timeout=timeout,
                    follow_redirects=False,
                    trust_env=False,
                ) as client:
                    with client.stream(
                        request_data.method,
                        request_data.url,
                        params=request_data.query_params,
                        headers=headers,
                        json=request_data.json_body,
                    ) as response:
                        status_code = response.status_code
                        retryable_status = status_code in {408, 425, 429} or 500 <= status_code <= 599
                        if retryable_status and retries_made < request_data.retry_count:
                            retries_made += 1
                            delay = min(0.1 * (2 ** (retries_made - 1)), 0.5)
                            if time.monotonic() + delay >= deadline:
                                return self._failure(
                                    "HTTP_REQUEST_TIMEOUT",
                                    "The HTTP request exceeded its total timeout.",
                                    started,
                                    retry_count=retries_made,
                                    status_code=status_code,
                                )
                            self.sleeper(delay)
                            continue

                        response_content = bytearray()
                        for chunk in response.iter_bytes(chunk_size=8192):
                            response_content.extend(chunk)
                            if len(response_content) > self.max_response_bytes:
                                return self._failure(
                                    "HTTP_RESPONSE_TOO_LARGE",
                                    "The HTTP response exceeds the allowed size.",
                                    started,
                                    retry_count=retries_made,
                                    status_code=status_code,
                                )
                            if time.monotonic() >= deadline:
                                return self._failure(
                                    "HTTP_REQUEST_TIMEOUT",
                                    "The HTTP request exceeded its total timeout.",
                                    started,
                                    retry_count=retries_made,
                                    status_code=status_code,
                                )

                        if time.monotonic() >= deadline:
                            return self._failure(
                                "HTTP_REQUEST_TIMEOUT",
                                "The HTTP request exceeded its total timeout.",
                                started,
                                retry_count=retries_made,
                                status_code=status_code,
                            )
                        if retryable_status and retries_made < request_data.retry_count:
                            retries_made += 1
                            self.sleeper(min(0.1 * (2 ** (retries_made - 1)), 0.5))
                            continue

                        body = self._decode_body(bytes(response_content), response.headers.get("content-type", ""))
                        body = redact_secret_values(body, credential_secret_values)
                        duration_ms = int((time.monotonic() - started) * 1000)
                        metadata = {
                            "action_type": self.type,
                            "action_version": self.version,
                            "attempts": retries_made + 1,
                            "response_bytes": len(response_content),
                            "content_type": response.headers.get("content-type", "")[:255],
                        }
                        if status_code >= 400:
                            return ActionResult(
                                success=False,
                                output={},
                                error=ActionError(
                                    "HTTP_RESPONSE_ERROR",
                                    "The HTTP endpoint returned an error response.",
                                    retryable=retryable_status,
                                ),
                                metadata=metadata,
                                duration_ms=duration_ms,
                                retry_count=retries_made,
                                status_code=status_code,
                            )
                        output = self.output_schema(status_code=status_code, body=body).model_dump()
                        return ActionResult(
                            success=True,
                            output=output,
                            metadata=metadata,
                            duration_ms=duration_ms,
                            retry_count=retries_made,
                            status_code=status_code,
                        )
            except httpx.TimeoutException:
                last_error = ActionError("HTTP_REQUEST_TIMEOUT", "The HTTP request timed out.", retryable=True)
            except httpx.NetworkError:
                last_error = ActionError("HTTP_NETWORK_ERROR", "The HTTP request could not reach its target.", retryable=True)
            except httpx.HTTPError:
                last_error = ActionError("HTTP_REQUEST_FAILED", "The HTTP request failed safely.")

            if not last_error.retryable or retries_made >= request_data.retry_count:
                return ActionResult(
                    success=False,
                    error=last_error,
                    metadata={"action_type": self.type, "action_version": self.version, "attempts": retries_made + 1},
                    duration_ms=int((time.monotonic() - started) * 1000),
                    retry_count=retries_made,
                    status_code=status_code,
                )
            retries_made += 1
            delay = min(0.1 * (2 ** (retries_made - 1)), 0.5)
            if time.monotonic() + delay >= deadline:
                return self._failure(
                    "HTTP_REQUEST_TIMEOUT",
                    "The HTTP request exceeded its total timeout.",
                    started,
                    retry_count=retries_made,
                )
            self.sleeper(delay)

    @staticmethod
    def _decode_body(body: bytes, content_type: str) -> Any:
        text = body.decode("utf-8", errors="replace")
        if "json" in content_type.lower():
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        return text

    @staticmethod
    def _failure(
        code: str,
        message: str,
        started: float,
        *,
        retry_count: int = 0,
        status_code: int | None = None,
    ) -> ActionResult:
        return ActionResult(
            success=False,
            error=ActionError(code, message),
            metadata={"action_type": "HTTP_REQUEST", "action_version": "1", "attempts": retry_count + 1},
            duration_ms=int((time.monotonic() - started) * 1000),
            retry_count=retry_count,
            status_code=status_code,
        )
