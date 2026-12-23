from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from fastapi import Depends, HTTPException, Request, Response

from app.config import Settings, settings, validate_rate_limit_backend, validate_rate_limit_redis_tls_url

logger = logging.getLogger("atlasops.rate_limit")

_REDIS_CONSUME_SCRIPT = """
local count = redis.call("INCR", KEYS[1])
local ttl = redis.call("PTTL", KEYS[1])
if ttl < 0 then
    redis.call("PEXPIRE", KEYS[1], ARGV[1])
    ttl = tonumber(ARGV[1])
end
return {count, ttl}
"""


@dataclass(frozen=True)
class RateLimitPolicy:
    limit: int
    window_seconds: int


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class RateLimitBackend(Protocol):
    shared: bool

    def consume(self, key: str, *, limit: int, window_seconds: int) -> tuple[int, int]: ...

    def ping(self) -> bool: ...


class InMemoryRateLimitBackend:
    """Process-local backend reserved for non-production development and tests."""

    shared = False

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._counters: dict[str, tuple[int, float]] = {}

    def consume(self, key: str, *, limit: int, window_seconds: int) -> tuple[int, int]:
        now = self._clock()
        with self._lock:
            count, reset_at = self._counters.get(key, (0, now + window_seconds))
            if reset_at <= now:
                count, reset_at = 0, now + window_seconds
            count += 1
            self._counters[key] = (count, reset_at)
            return count, max(0, math.ceil(reset_at - now))

    def ping(self) -> bool:
        return True


class RedisRateLimitBackend:
    """Atomic fixed-window counter backed by a shared Redis-compatible service."""

    shared = True

    def __init__(self, redis_url: str) -> None:
        from redis import Redis

        if redis_url.lower().startswith("rediss://"):
            validate_rate_limit_redis_tls_url(redis_url)
        options = {
            "decode_responses": False,
            "socket_connect_timeout": 2,
            "socket_timeout": 2,
            "health_check_interval": 30,
        }
        if redis_url.lower().startswith("rediss://"):
            options.update({"ssl_cert_reqs": "required", "ssl_check_hostname": True})
        self._client = Redis.from_url(redis_url, **options)

    def consume(self, key: str, *, limit: int, window_seconds: int) -> tuple[int, int]:
        count, ttl_ms = self._client.eval(
            _REDIS_CONSUME_SCRIPT,
            1,
            key,
            window_seconds * 1000,
        )
        return int(count), max(0, math.ceil(int(ttl_ms) / 1000))

    def ping(self) -> bool:
        return bool(self._client.ping())


def trusted_client_ip(request: Request, trusted_proxy_ranges: list[str]) -> str:
    """Resolve X-Forwarded-For only when the direct TCP peer is explicitly trusted."""
    client = request.scope.get("client")
    if not client or not client[0]:
        return "unknown"
    peer_text = str(client[0])
    try:
        peer = ipaddress.ip_address(peer_text)
    except ValueError:
        return peer_text[:128]

    trusted_networks = []
    for configured_range in trusted_proxy_ranges:
        try:
            trusted_networks.append(ipaddress.ip_network(configured_range, strict=False))
        except ValueError:
            continue
    if not any(peer in network for network in trusted_networks):
        return peer.compressed

    forwarded = request.headers.get("X-Forwarded-For", "")
    if not forwarded or len(forwarded) > 2048:
        return peer.compressed
    try:
        chain = [ipaddress.ip_address(part.strip()) for part in forwarded.split(",")]
    except ValueError:
        return peer.compressed
    if not chain or len(chain) > 16:
        return peer.compressed

    chain.append(peer)
    index = len(chain) - 1
    while index > 0 and any(chain[index] in network for network in trusted_networks):
        index -= 1
    return chain[index].compressed


class RateLimiter:
    def __init__(
        self,
        backend: RateLimitBackend,
        *,
        key_secret: str,
        trusted_proxy_ranges: list[str],
        policies: dict[str, RateLimitPolicy],
    ) -> None:
        self.backend = backend
        self._key_secret = key_secret.encode("utf-8")
        self._trusted_proxy_ranges = trusted_proxy_ranges
        self._policies = policies

    @property
    def backend_shared(self) -> bool:
        return self.backend.shared

    def health_status(self) -> str:
        try:
            return "healthy" if self.backend.ping() else "unavailable"
        except Exception:
            logger.error("Rate-limit backend health check failed")
            return "unavailable"

    def check(
        self,
        request: Request,
        *,
        category: str,
        principal: str | None = None,
        resource: str | None = None,
    ) -> RateLimitDecision:
        policy = self._policies[category]
        identity = principal or trusted_client_ip(request, self._trusted_proxy_ranges)
        material = "\0".join((category, identity, resource or ""))
        digest = hmac.new(self._key_secret, material.encode("utf-8"), hashlib.sha256).hexdigest()
        key = f"atlasops:rate:{category}:{digest}"
        try:
            count, retry_after = self.backend.consume(
                key,
                limit=policy.limit,
                window_seconds=policy.window_seconds,
            )
        except Exception:
            logger.error("Shared rate-limit backend request failed", extra={"rate_limit_category": category})
            raise HTTPException(
                status_code=503,
                detail={"code": "RATE_LIMIT_UNAVAILABLE", "message": "Request protection is temporarily unavailable."},
                headers={"Retry-After": "1"},
            ) from None
        return RateLimitDecision(
            allowed=count <= policy.limit,
            limit=policy.limit,
            remaining=max(0, policy.limit - count),
            retry_after=max(1, retry_after),
        )


def _policies_from_settings(config: Settings) -> dict[str, RateLimitPolicy]:
    return {
        "auth_login": RateLimitPolicy(config.rate_limit_auth_login_limit, config.rate_limit_auth_login_window_seconds),
        "auth_register": RateLimitPolicy(config.rate_limit_auth_register_limit, config.rate_limit_auth_register_window_seconds),
        "auth_session": RateLimitPolicy(config.rate_limit_auth_session_limit, config.rate_limit_auth_session_window_seconds),
        "webhook": RateLimitPolicy(config.rate_limit_webhook_limit, config.rate_limit_webhook_window_seconds),
        "workflow": RateLimitPolicy(config.rate_limit_workflow_limit, config.rate_limit_workflow_window_seconds),
        "ai_workflow": RateLimitPolicy(config.rate_limit_ai_workflow_limit, config.rate_limit_ai_workflow_window_seconds),
        "evaluation": RateLimitPolicy(config.rate_limit_evaluation_limit, config.rate_limit_evaluation_window_seconds),
    }


def _is_ai_workflow(db, workflow_id: str, tenant_id: str | None) -> bool:
    from app.models import Workflow, WorkflowVersion

    query = db.query(Workflow).filter_by(id=workflow_id)
    if tenant_id:
        query = query.filter_by(tenant_id=tenant_id)
    workflow = query.one_or_none()
    if workflow is None:
        return False
    version_id = workflow.published_version_id or workflow.current_version_id
    if not version_id:
        return False
    version = db.query(WorkflowVersion).filter_by(id=version_id, workflow_id=workflow.id).one_or_none()
    if version is None:
        return False
    for step in (version.definition or {}).get("steps", []):
        if not isinstance(step, dict):
            continue
        config = step.get("config")
        action_type = step.get("action_type")
        if not action_type and isinstance(config, dict):
            action_type = config.get("action_type")
        if str(action_type or step.get("type") or "").upper() in {"AI_CLASSIFY", "AI_EXTRACT"}:
            return True
    return False


def _workflow_id_for_request(request: Request, db, tenant_id: str | None) -> str | None:
    workflow_id = request.path_params.get("workflow_id")
    if workflow_id:
        return str(workflow_id)
    execution_id = request.path_params.get("execution_id")
    if not execution_id or not tenant_id:
        return None

    from app.models import WorkflowExecution

    execution = (
        db.query(WorkflowExecution)
        .filter_by(id=str(execution_id), tenant_id=tenant_id)
        .one_or_none()
    )
    return execution.workflow_id if execution else None


def _raise_if_limited(response: Response, decision: RateLimitDecision) -> None:
    headers = {
        "RateLimit-Limit": str(decision.limit),
        "RateLimit-Remaining": str(decision.remaining),
        "RateLimit-Reset": str(decision.retry_after),
    }
    response.headers.update(headers)
    if not decision.allowed:
        headers["Retry-After"] = str(decision.retry_after)
        raise HTTPException(
            status_code=429,
            detail={"code": "RATE_LIMIT_EXCEEDED", "message": "Too many requests. Please retry later."},
            headers=headers,
        )


def rate_limit_dependency(
    category: str,
    *,
    authenticated: bool = False,
    ai_workflow: bool = False,
):
    from app.api.dependencies import get_current_identity
    from app.database import get_db
    from app.identity import CurrentIdentity
    from sqlalchemy.orm import Session

    if authenticated:
        def enforce_authenticated(
            request: Request,
            response: Response,
            identity: CurrentIdentity = Depends(get_current_identity),
            db: Session = Depends(get_db),
        ) -> None:
            principal = (
                f"{identity.tenant_id}:{identity.user_id}"
                if identity.authenticated and identity.user_id
                else None
            )
            if not ai_workflow:
                _raise_if_limited(
                    response, rate_limiter.check(request, category=category, principal=principal)
                )
            workflow_id = _workflow_id_for_request(request, db, identity.tenant_id) if ai_workflow else None
            if ai_workflow and workflow_id and _is_ai_workflow(db, workflow_id, identity.tenant_id):
                _raise_if_limited(
                    response,
                    rate_limiter.check(request, category=category, principal=principal),
                )

        return enforce_authenticated

    if ai_workflow:
        def enforce_public_ai_workflow(
            request: Request,
            response: Response,
            db: Session = Depends(get_db),
        ) -> None:
            workflow_id = str(request.path_params.get("workflow_id", ""))
            _raise_if_limited(response, rate_limiter.check(request, category=category))
            _raise_if_limited(
                response,
                rate_limiter.check(request, category=category, resource=workflow_id),
            )
            if _is_ai_workflow(db, workflow_id, None):
                _raise_if_limited(
                    response,
                    rate_limiter.check(request, category="ai_workflow"),
                )

        return enforce_public_ai_workflow

    def enforce_public(request: Request, response: Response) -> None:
        resource = request.path_params.get("workflow_id") if category == "webhook" else None
        _raise_if_limited(
            response,
            rate_limiter.check(request, category=category, resource=resource),
        )

    return enforce_public


_DEV_KEY_SECRET = "atlasops-development-rate-limit-key-not-for-production"
validate_rate_limit_backend(
    settings.rate_limit_redis_url,
    settings.rate_limit_key_secret,
    production=settings.auth_mode in {"staging", "production"},
)
_default_backend: RateLimitBackend
if settings.rate_limit_redis_url:
    _default_backend = RedisRateLimitBackend(settings.rate_limit_redis_url)
else:
    _default_backend = InMemoryRateLimitBackend()
rate_limiter = RateLimiter(
    _default_backend,
    key_secret=settings.rate_limit_key_secret or _DEV_KEY_SECRET,
    trusted_proxy_ranges=settings.forwarded_allow_ips,
    policies=_policies_from_settings(settings),
)


def rate_limit_health_status() -> str:
    if not rate_limiter.backend_shared and settings.auth_mode in {"staging", "production"}:
        return "unavailable"
    return rate_limiter.health_status()
