from __future__ import annotations

import re
import runpy
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def test_compose_passes_shared_production_settings_to_api_worker_and_scheduler() -> None:
    compose_file = Path(__file__).resolve().parents[3] / "docker-compose.yml"
    compose = compose_file.read_text(encoding="utf-8")
    service_headers = list(re.finditer(r"(?m)^  ([a-z][a-z0-9_-]*):\s*$", compose))
    service_sections = {
        match.group(1): compose[
            match.start() : service_headers[index + 1].start()
            if index + 1 < len(service_headers)
            else len(compose)
        ]
        for index, match in enumerate(service_headers)
    }

    required_settings = (
        "APP_ENV",
        "DATABASE_URL",
        "DATABASE_SSL_ROOT_CERT",
        "CORS_ORIGINS",
    )
    for service in ("api", "worker", "scheduler"):
        section = service_sections[service]
        for setting in required_settings:
            assert re.search(rf"(?m)^      {setting}:", section), (
                f"Compose service {service!r} must receive {setting}."
            )

    for setting in required_settings:
        values = {
            service: re.search(rf"(?m)^      {setting}: (.+)$", service_sections[service]).group(1)
            for service in ("api", "worker", "scheduler")
        }
        assert len(set(values.values())) == 1, f"Compose services must share {setting}."

    api_section = service_sections["api"]
    assert re.search(r"(?m)^      RATE_LIMIT_REDIS_URL:", api_section)
    assert re.search(r"(?m)^      RATE_LIMIT_KEY_SECRET:", api_section)
    assert "--no-proxy-headers" in (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")


def test_production_rate_limiter_requires_tls_redis_and_shared_key() -> None:
    from app.config import parse_forwarded_allow_ips, validate_rate_limit_backend

    validate_rate_limit_backend(None, "", production=False)
    with pytest.raises(ValueError, match="RATE_LIMIT_REDIS_URL"):
        validate_rate_limit_backend(None, "a-long-enough-secret-value-for-prod", production=True)
    with pytest.raises(ValueError, match="rediss://"):
        validate_rate_limit_backend("redis://cache.example.com:6379/0", "a-long-enough-secret-value-for-prod", production=True)
    with pytest.raises(ValueError, match="at least 32"):
        validate_rate_limit_backend("rediss://cache.example.com:6380/0", "short", production=True)
    validate_rate_limit_backend(
        "rediss://cache.example.com:6380/0",
        "a-long-enough-secret-value-for-prod",
        production=True,
    )
    with pytest.raises(ValueError, match="certificate verification"):
        validate_rate_limit_backend(
            "rediss://cache.example.com:6380/0?ssl_cert_reqs=none",
            "a-long-enough-secret-value-for-prod",
            production=True,
        )
    with pytest.raises(ValueError, match="hostname verification"):
        validate_rate_limit_backend(
            "rediss://cache.example.com:6380/0?ssl_check_hostname=false",
            "a-long-enough-secret-value-for-prod",
            production=True,
        )
    assert parse_forwarded_allow_ips("10.0.0.0/8,192.0.2.10", production=True) == [
        "10.0.0.0/8",
        "192.0.2.10",
    ]
    with pytest.raises(ValueError, match="must not trust all"):
        parse_forwarded_allow_ips("0.0.0.0/0", production=True)
    with pytest.raises(ValueError, match="must not trust all"):
        parse_forwarded_allow_ips("::/0", production=True)


@pytest.mark.parametrize(
    ("app_env", "expected"),
    [
        ("development", "development"),
        ("test", "test"),
        ("staging", "staging"),
        ("production", "production"),
        ("dev", "development"),
        ("prod", "production"),
    ],
)
def test_auth_mode_accepts_only_known_environment_names(app_env: str, expected: str) -> None:
    from app.config import resolve_auth_mode

    assert resolve_auth_mode(app_env, None) == expected


@pytest.mark.parametrize("app_env", ["prod-like", "productionn", "unknown"])
def test_auth_mode_rejects_unknown_environment_names(app_env: str) -> None:
    from app.config import resolve_auth_mode

    with pytest.raises(ValueError, match="APP_ENV"):
        resolve_auth_mode(app_env, None)


def test_staging_preflight_suppresses_validation_output() -> None:
    preflight_path = Path(__file__).resolve().parents[3] / "scripts" / "staging_preflight.py"
    preflight = runpy.run_path(str(preflight_path), run_name="staging_preflight_test")
    output = StringIO()
    with patch(
        "subprocess.run",
        return_value=SimpleNamespace(returncode=1, stdout=b"secret-value", stderr=b"secret-value"),
    ), redirect_stdout(output):
        assert preflight["main"]() == 1

    assert "secret-value" not in output.getvalue()
    assert "Secret values and validation output were suppressed." in output.getvalue()


def test_staging_preflight_success_does_not_claim_connectivity() -> None:
    preflight_path = Path(__file__).resolve().parents[3] / "scripts" / "staging_preflight.py"
    preflight = runpy.run_path(str(preflight_path), run_name="staging_preflight_test")
    output = StringIO()
    with patch("subprocess.run", return_value=SimpleNamespace(returncode=0)), redirect_stdout(output):
        assert preflight["main"]() == 0

    assert "configuration is valid" in output.getvalue()
    assert "connectivity and deployment health were not tested" in output.getvalue()
