from __future__ import annotations

import logging

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

import app.rate_limiter as rate_limit_module
from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.rate_limiter import (
    InMemoryRateLimitBackend,
    RateLimitPolicy,
    RateLimitBackend,
    RateLimiter,
    RedisRateLimitBackend,
    _raise_if_limited,
    trusted_client_ip,
)


def make_request(peer: str, forwarded_for: str | None = None) -> Request:
    headers = []
    if forwarded_for is not None:
        headers.append((b"x-forwarded-for", forwarded_for.encode("ascii")))
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": headers,
            "client": (peer, 54321),
            "server": ("testserver", 80),
        }
    )


def make_limiter(
    backend: RateLimitBackend,
    *,
    policies: dict[str, RateLimitPolicy] | None = None,
    trusted_proxy_ranges: list[str] | None = None,
) -> RateLimiter:
    return RateLimiter(
        backend,
        key_secret="test-key-secret-do-not-use-outside-tests",
        trusted_proxy_ranges=trusted_proxy_ranges or [],
        policies=policies or {"test": RateLimitPolicy(2, 60)},
    )


def test_requests_within_limit_pass_and_over_limit_has_retry_metadata() -> None:
    limiter = make_limiter(InMemoryRateLimitBackend(), policies={"test": RateLimitPolicy(2, 60)})
    request = make_request("203.0.113.10")

    assert limiter.check(request, category="test").allowed
    assert limiter.check(request, category="test").allowed

    response = Response()
    with pytest.raises(HTTPException) as denied:
        _raise_if_limited(response, limiter.check(request, category="test"))
    assert denied.value.status_code == 429
    assert denied.value.headers["Retry-After"].isdigit()
    assert denied.value.headers["RateLimit-Limit"] == "2"
    assert denied.value.headers["RateLimit-Remaining"] == "0"
    assert response.headers["RateLimit-Limit"] == "2"


def test_separate_limiter_instances_share_counters_and_isolate_principals() -> None:
    shared_store = InMemoryRateLimitBackend()
    policy = {"test": RateLimitPolicy(1, 60)}
    first = make_limiter(shared_store, policies=policy)
    second = make_limiter(shared_store, policies=policy)
    request = make_request("203.0.113.10")

    assert first.check(request, category="test", principal="tenant-a:user-a").allowed
    assert not second.check(request, category="test", principal="tenant-a:user-a").allowed
    assert second.check(request, category="test", principal="tenant-b:user-b").allowed
    assert second.check(request, category="test", principal="tenant-a:user-b").allowed


def test_forwarded_ip_is_ignored_unless_peer_is_an_explicit_trusted_proxy() -> None:
    spoofed = "198.51.100.66"
    direct = make_request("203.0.113.10", spoofed)
    untrusted_proxy = make_request("192.0.2.8", spoofed)
    trusted_proxy_chain = make_request(
        "10.2.0.8",
        "198.51.100.66, 203.0.113.27, 10.1.0.9",
    )

    assert trusted_client_ip(direct, []) == "203.0.113.10"
    assert trusted_client_ip(untrusted_proxy, ["10.0.0.0/8"]) == "192.0.2.8"
    assert trusted_client_ip(trusted_proxy_chain, ["10.0.0.0/8"]) == "203.0.113.27"
    assert trusted_client_ip(make_request("10.2.0.8", spoofed), []) == "10.2.0.8"


def test_rate_limit_keys_and_backend_errors_do_not_leak_identifiers(caplog) -> None:
    class CapturingBackend(InMemoryRateLimitBackend):
        last_key = ""

        def consume(self, key: str, *, limit: int, window_seconds: int) -> tuple[int, int]:
            self.last_key = key
            return super().consume(key, limit=limit, window_seconds=window_seconds)

    backend = CapturingBackend()
    limiter = make_limiter(backend)
    request = make_request("203.0.113.42", "198.51.100.8")
    request.scope["headers"].extend(
        [
            (b"cookie", b"atlas_session=private-session-token"),
            (b"authorization", b"Bearer private-api-token"),
        ]
    )
    limiter.check(request, category="test", principal="tenant-uuid:user-uuid")
    assert "203.0.113.42" not in backend.last_key
    assert "198.51.100.8" not in backend.last_key
    assert "tenant-uuid" not in backend.last_key
    assert "private-session-token" not in backend.last_key
    assert "private-api-token" not in backend.last_key

    class FailedBackend:
        shared = True

        def consume(self, *_args, **_kwargs):
            raise ConnectionError("redis://private-user:private-password@internal:6379")

        def ping(self) -> bool:
            raise ConnectionError("redis://private-user:private-password@internal:6379")

    failed = RateLimiter(
        FailedBackend(),
        key_secret="test-key-secret-do-not-use-outside-tests",
        trusted_proxy_ranges=[],
        policies={"test": RateLimitPolicy(1, 60)},
    )
    with caplog.at_level(logging.ERROR, logger="atlasops.rate_limit"):
        with pytest.raises(HTTPException) as unavailable:
            failed.check(make_request("203.0.113.42"), category="test")
    assert unavailable.value.status_code == 503
    assert unavailable.value.headers["Retry-After"] == "1"
    assert "private-password" not in caplog.text
    assert "internal:6379" not in caplog.text


def test_production_and_staging_never_use_the_process_local_backend(monkeypatch) -> None:
    monkeypatch_error = None
    try:
        from app.config import validate_rate_limit_backend

        validate_rate_limit_backend(None, "test-key-secret-do-not-use-outside-tests", production=True)
    except ValueError as exc:
        monkeypatch_error = exc
    assert monkeypatch_error is not None
    assert "RATE_LIMIT_REDIS_URL" in str(monkeypatch_error)
    validate_rate_limit_backend(None, "", production=False)
    monkeypatch.setattr(settings, "auth_mode", "staging")
    monkeypatch.setattr(
        rate_limit_module,
        "rate_limiter",
        make_limiter(InMemoryRateLimitBackend()),
    )
    assert rate_limit_module.rate_limit_health_status() == "unavailable"


def test_redis_backend_uses_tls_verification_and_shared_atomic_counter(monkeypatch) -> None:
    import redis

    class FakeSharedRedis:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}

        def eval(self, script: str, key_count: int, key: str, window_ms: int):
            assert "INCR" in script and "PEXPIRE" in script
            assert key_count == 1 and window_ms > 0
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key], window_ms

        def ping(self) -> bool:
            return True

    fake_redis = FakeSharedRedis()
    options_seen: list[dict] = []

    def from_url(_url: str, **options):
        options_seen.append(options)
        return fake_redis

    monkeypatch.setattr(redis.Redis, "from_url", from_url)
    policy = {"test": RateLimitPolicy(1, 30)}
    first = RateLimiter(
        RedisRateLimitBackend("rediss://cache.example.com:6380/0"),
        key_secret="test-key-secret-do-not-use-outside-tests",
        trusted_proxy_ranges=[],
        policies=policy,
    )
    second = RateLimiter(
        RedisRateLimitBackend("rediss://cache.example.com:6380/0"),
        key_secret="test-key-secret-do-not-use-outside-tests",
        trusted_proxy_ranges=[],
        policies=policy,
    )
    request = make_request("203.0.113.10")
    assert first.check(request, category="test").allowed
    assert not second.check(request, category="test").allowed
    assert all(options["ssl_cert_reqs"] == "required" for options in options_seen)
    assert all(options["ssl_check_hostname"] is True for options in options_seen)


@pytest.fixture
def rate_limited_api(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'rate-limit-api.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    monkeypatch.setattr(settings, "auth_mode", "production")
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "session_cookie_secure", True)
    policies = {
        "auth_login": RateLimitPolicy(1, 60),
        "auth_register": RateLimitPolicy(1, 60),
        "auth_session": RateLimitPolicy(100, 60),
        "webhook": RateLimitPolicy(100, 60),
        "workflow": RateLimitPolicy(10, 60),
        "ai_workflow": RateLimitPolicy(1, 60),
        "evaluation": RateLimitPolicy(1, 60),
        "test": RateLimitPolicy(1, 60),
    }
    limiter = make_limiter(InMemoryRateLimitBackend(), policies=policies)
    monkeypatch.setattr(rate_limit_module, "rate_limiter", limiter)

    def override_db():
        yield session

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app, base_url="https://testserver")
    try:
        yield client, session, limiter
    finally:
        app.dependency_overrides.clear()
        client.close()
        session.close()
        engine.dispose()


def test_auth_routes_are_rate_limited_and_forwarded_headers_cannot_bypass(rate_limited_api) -> None:
    client, _db, _limiter = rate_limited_api
    registration = {
        "email": "rate-limit-owner@example.com",
        "password": "CorrectHorseBattery7",
        "display_name": "Rate Limit Owner",
        "organisation_name": "Rate Limit Test",
    }
    assert client.post("/api/v1/auth/register", json=registration).status_code == 201
    blocked_register = client.post(
        "/api/v1/auth/register",
        json={**registration, "email": "other-rate-limit-owner@example.com"},
        headers={
            "X-Forwarded-For": "198.51.100.10",
            "Origin": "http://localhost:3000",
        },
    )
    assert blocked_register.status_code == 429
    assert blocked_register.headers["Retry-After"].isdigit()
    assert blocked_register.headers["RateLimit-Limit"] == "1"
    exposed = blocked_register.headers["Access-Control-Expose-Headers"].lower()
    assert "retry-after" in exposed and "ratelimit-limit" in exposed

    login_body = {"email": registration["email"], "password": registration["password"]}
    assert client.post(
        "/api/v1/auth/login",
        json=login_body,
        headers={"X-Forwarded-For": "198.51.100.10"},
    ).status_code == 200
    denied = client.post(
        "/api/v1/auth/login",
        json=login_body,
        headers={"X-Forwarded-For": "203.0.113.99"},
    )
    assert denied.status_code == 429
    assert denied.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    assert "203.0.113.99" not in denied.text


def test_workflow_ai_and_evaluation_submissions_are_rate_limited(rate_limited_api) -> None:
    client, _db, _limiter = rate_limited_api
    registered = client.post(
        "/api/v1/auth/register",
        json={
            "email": "compute-owner@example.com",
            "password": "CorrectHorseBattery7",
            "display_name": "Compute Owner",
            "organisation_name": "Compute Test",
        },
    )
    assert registered.status_code == 201
    csrf = client.cookies["atlas_csrf"]
    mutation_headers = {"X-CSRF-Token": csrf}

    for name, step in (
        ("Ordinary", {"id": "request", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/resource"}}),
        ("AI", {"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "classify this", "labels": ["A", "B"]}}),
        ("AI second workflow", {"id": "classify", "type": "AI_CLASSIFY", "config": {"text": "classify this", "labels": ["A", "B"]}}),
    ):
        created = client.post(
            "/api/v1/workflows",
            headers=mutation_headers,
            json={"name": name, "definition": {"trigger": {"type": "manual"}, "steps": [step]}},
        )
        assert created.status_code == 201, created.text
        workflow_id = created.json()["id"]
        published = client.post(f"/api/v1/workflows/{workflow_id}/publish", headers=mutation_headers)
        assert published.status_code == 200, published.text
        body = {"trigger_type": "manual", "payload": {"text": "synthetic"}}
        first = client.post(
            f"/api/v1/workflows/{workflow_id}/execute",
            json=body,
            headers=mutation_headers,
        )
        if name == "AI second workflow":
            assert first.status_code == 429
            continue
        assert first.status_code == 202, first.text
        second = client.post(
            f"/api/v1/workflows/{workflow_id}/execute",
            json=body,
            headers=mutation_headers,
        )
        if name == "AI":
            assert second.status_code == 429
        else:
            assert second.status_code == 202

    evaluation_body = {"dataset_version_id": "missing-version"}
    first_eval = client.post(
        "/api/v1/evaluations/runs",
        json=evaluation_body,
        headers=mutation_headers,
    )
    assert first_eval.status_code == 404
    second_eval = client.post(
        "/api/v1/evaluations/runs",
        json=evaluation_body,
        headers=mutation_headers,
    )
    assert second_eval.status_code == 429


def test_webhook_invalid_signatures_are_counted_before_handler(rate_limited_api) -> None:
    client, _db, limiter = rate_limited_api
    limiter._policies["webhook"] = RateLimitPolicy(1, 60)
    first = client.post(
        "/api/v1/webhooks/nonexistent-workflow",
        json={"synthetic": True},
    )
    assert first.status_code == 404
    second = client.post(
        "/api/v1/webhooks/different-nonexistent-workflow",
        json={"synthetic": True},
    )
    assert second.status_code == 429


def test_execution_retry_is_rate_limited(rate_limited_api) -> None:
    client, _db, limiter = rate_limited_api
    limiter._policies["workflow"] = RateLimitPolicy(2, 60)
    registered = client.post(
        "/api/v1/auth/register",
        json={
            "email": "retry-owner@example.com",
            "password": "CorrectHorseBattery7",
            "display_name": "Retry Owner",
            "organisation_name": "Retry Test",
        },
    )
    assert registered.status_code == 201
    csrf = client.cookies["atlas_csrf"]
    headers = {"X-CSRF-Token": csrf}
    created = client.post(
        "/api/v1/workflows",
        headers=headers,
        json={
            "name": "Retry target",
            "definition": {
                "trigger": {"type": "manual"},
                "steps": [{"id": "request", "type": "HTTP_REQUEST", "config": {"url": "https://api.example.com/resource"}}],
            },
        },
    )
    assert created.status_code == 201
    workflow_id = created.json()["id"]
    published = client.post(f"/api/v1/workflows/{workflow_id}/publish", headers=headers)
    assert published.status_code == 200
    execution = client.post(
        f"/api/v1/workflows/{workflow_id}/execute",
        json={"trigger_type": "manual", "payload": {}},
        headers=headers,
    )
    assert execution.status_code == 202
    execution_id = execution.json()["execution_id"]
    retry_url = f"/api/v1/executions/{execution_id}/retry"
    assert client.post(retry_url, json={}, headers=headers).status_code == 409
    blocked = client.post(retry_url, json={}, headers=headers)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"].isdigit()


def test_production_shared_backend_failure_is_fail_closed_and_ready_is_degraded(rate_limited_api, monkeypatch) -> None:
    client, _db, _limiter = rate_limited_api

    class UnavailableBackend:
        shared = True

        def consume(self, *_args, **_kwargs):
            raise ConnectionError("private redis URL and password")

        def ping(self) -> bool:
            return False

    failing_limiter = make_limiter(
        UnavailableBackend(),
        policies={"auth_login": RateLimitPolicy(10, 60)},
    )
    monkeypatch.setattr(rate_limit_module, "rate_limiter", failing_limiter)
    limited = client.post(
        "/api/v1/auth/login",
        json={"email": "unknown@example.com", "password": "IncorrectPassword77"},
    )
    assert limited.status_code == 503
    assert limited.headers["Retry-After"] == "1"
    assert "private redis" not in limited.text
    assert client.get("/ready").status_code == 503
