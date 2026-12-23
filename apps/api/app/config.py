from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlsplit

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field


def resolve_auth_mode(app_env: str | None, explicit_auth_mode: str | None) -> str:
    app_env_name = (app_env or "development").strip().lower()
    app_env_name = {"dev": "development", "prod": "production"}.get(app_env_name, app_env_name)
    explicit_mode = (explicit_auth_mode or "").strip().lower()
    if app_env_name not in {"development", "test", "staging", "production"}:
        raise ValueError("APP_ENV must be development, test, staging, or production.")
    if app_env_name == "production":
        return "production"
    if app_env_name == "staging":
        return "production" if explicit_mode == "production" else "staging"
    if explicit_mode and explicit_mode not in {"development", "test", "staging", "production"}:
        raise ValueError("AUTH_MODE must be development, test, staging, or production.")
    if explicit_mode:
        return explicit_mode
    return app_env_name or "development"


def parse_cors_origins(value: str, *, production: bool) -> list[str]:
    origins = [origin.strip().rstrip("/") for origin in value.split(",") if origin.strip()]
    if not origins:
        raise ValueError("CORS_ORIGINS must contain at least one allowed origin.")
    if production:
        for origin in origins:
            parsed = urlsplit(origin)
            try:
                has_valid_port = parsed.port is None or 1 <= parsed.port <= 65535
            except ValueError:
                has_valid_port = False
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
                or not has_valid_port
            ):
                raise ValueError("Production CORS_ORIGINS must contain only valid HTTPS origins.")
    return origins


def validate_production_database_tls(database_url: str, ssl_root_cert: str | None) -> None:
    try:
        database_query = parse_qs(urlsplit(database_url).query, keep_blank_values=True)
    except ValueError as exc:
        raise ValueError("Staging and production DATABASE_URL must configure verified PostgreSQL TLS.") from exc

    if database_query.get("sslmode") != ["verify-full"]:
        raise ValueError("Staging and production DATABASE_URL must set sslmode=verify-full.")

    url_ca_values = database_query.get("sslrootcert", [])
    if len(url_ca_values) > 1 or (ssl_root_cert and url_ca_values):
        raise ValueError("Configure the PostgreSQL CA certificate in only one place.")
    ca_path_value = ssl_root_cert or (url_ca_values[0] if url_ca_values else "")
    if not ca_path_value:
        raise ValueError("Staging and production PostgreSQL requires DATABASE_SSL_ROOT_CERT or DATABASE_URL sslrootcert.")

    ca_path = Path(ca_path_value)
    if not ca_path.is_absolute() or not ca_path.is_file() or not os.access(ca_path, os.R_OK):
        raise ValueError("The configured staging/production PostgreSQL CA certificate must be an absolute, readable file.")


def validate_rate_limit_backend(
    redis_url: str | None,
    key_secret: str,
    *,
    production: bool,
) -> None:
    if production and not redis_url:
        raise ValueError("RATE_LIMIT_REDIS_URL must be configured in production.")
    if production and redis_url:
        try:
            parsed = urlsplit(redis_url)
            port = parsed.port
            valid_redis_url = (
                parsed.scheme == "rediss"
                and bool(parsed.hostname)
                and (port is None or 1 <= port <= 65535)
            )
        except ValueError:
            valid_redis_url = False
        if not valid_redis_url:
            raise ValueError("Production rate limiting requires a valid rediss:// URL.")
    if redis_url and redis_url.lower().startswith("rediss://"):
        validate_rate_limit_redis_tls_url(redis_url)
    if production and len(key_secret.encode("utf-8")) < 32:
        raise ValueError("RATE_LIMIT_KEY_SECRET must contain at least 32 characters in production.")


def validate_rate_limit_redis_tls_url(redis_url: str) -> None:
    try:
        query = parse_qsl(urlsplit(redis_url).query, keep_blank_values=True)
    except ValueError as exc:
        raise ValueError("Rate-limit Redis TLS options are invalid.") from exc

    for key, value in query:
        normalized_key = key.lower()
        if normalized_key == "ssl_cert_reqs":
            if key != "ssl_cert_reqs" or value.lower() != "required":
                raise ValueError("Rate-limit Redis TLS must require certificate verification.")
        elif normalized_key == "ssl_check_hostname":
            if key != "ssl_check_hostname" or value.lower() != "true":
                raise ValueError("Rate-limit Redis TLS must require hostname verification.")


def parse_forwarded_allow_ips(value: str, *, production: bool) -> list[str]:
    ranges = [address.strip() for address in value.split(",") if address.strip()]
    if production and "*" in ranges:
        raise ValueError("Production FORWARDED_ALLOW_IPS must not trust all proxy sources.")
    try:
        networks = [ipaddress.ip_network(address, strict=False) for address in ranges]
    except ValueError as exc:
        raise ValueError("FORWARDED_ALLOW_IPS must contain valid IP addresses or CIDR ranges.") from exc
    if production and any(network.prefixlen == 0 for network in networks):
        raise ValueError("Production FORWARDED_ALLOW_IPS must not trust all proxy sources.")
    return ranges


class Settings(BaseModel):
    app_name: str = "AtlasOps API"
    app_env: str = "development"
    auth_mode: str = "development"
    registration_enabled: bool = True
    session_ttl_hours: int = Field(default=12, ge=1, le=168)
    session_cookie_secure: bool = False
    database_url: str = Field(default="sqlite:///./atlasops.db", alias="DATABASE_URL")
    database_ssl_root_cert: str | None = Field(default=None, alias="DATABASE_SSL_ROOT_CERT")
    rate_limit_redis_url: str | None = Field(default=None, alias="RATE_LIMIT_REDIS_URL")
    rate_limit_key_secret: str = Field(default="", alias="RATE_LIMIT_KEY_SECRET")
    forwarded_allow_ips: list[str] = Field(default_factory=list)
    rate_limit_auth_login_limit: int = Field(default=10, ge=1, alias="RATE_LIMIT_AUTH_LOGIN_LIMIT")
    rate_limit_auth_login_window_seconds: int = Field(default=60, ge=1, alias="RATE_LIMIT_AUTH_LOGIN_WINDOW_SECONDS")
    rate_limit_auth_register_limit: int = Field(default=5, ge=1, alias="RATE_LIMIT_AUTH_REGISTER_LIMIT")
    rate_limit_auth_register_window_seconds: int = Field(default=3600, ge=1, alias="RATE_LIMIT_AUTH_REGISTER_WINDOW_SECONDS")
    rate_limit_auth_session_limit: int = Field(default=60, ge=1, alias="RATE_LIMIT_AUTH_SESSION_LIMIT")
    rate_limit_auth_session_window_seconds: int = Field(default=60, ge=1, alias="RATE_LIMIT_AUTH_SESSION_WINDOW_SECONDS")
    rate_limit_webhook_limit: int = Field(default=60, ge=1, alias="RATE_LIMIT_WEBHOOK_LIMIT")
    rate_limit_webhook_window_seconds: int = Field(default=60, ge=1, alias="RATE_LIMIT_WEBHOOK_WINDOW_SECONDS")
    rate_limit_workflow_limit: int = Field(default=30, ge=1, alias="RATE_LIMIT_WORKFLOW_LIMIT")
    rate_limit_workflow_window_seconds: int = Field(default=60, ge=1, alias="RATE_LIMIT_WORKFLOW_WINDOW_SECONDS")
    rate_limit_ai_workflow_limit: int = Field(default=5, ge=1, alias="RATE_LIMIT_AI_WORKFLOW_LIMIT")
    rate_limit_ai_workflow_window_seconds: int = Field(default=60, ge=1, alias="RATE_LIMIT_AI_WORKFLOW_WINDOW_SECONDS")
    rate_limit_evaluation_limit: int = Field(default=3, ge=1, alias="RATE_LIMIT_EVALUATION_LIMIT")
    rate_limit_evaluation_window_seconds: int = Field(default=3600, ge=1, alias="RATE_LIMIT_EVALUATION_WINDOW_SECONDS")
    cors_origins: list[str] = ["http://localhost:3000"]
    log_level: str = "INFO"
    worker_poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)
    worker_lease_seconds: int = Field(default=900, ge=30, le=86400)
    worker_max_attempts: int = Field(default=3, ge=1, le=10)
    worker_retry_base_delay_seconds: float = Field(default=1.0, gt=0, le=300)
    worker_retry_max_delay_seconds: float = Field(default=30.0, gt=0, le=3600)
    scheduler_poll_interval_seconds: float = Field(default=30.0, ge=1, le=3600)
    credential_encryption_keys: list[str] = Field(default_factory=list)
    credential_encryption_key_version: str = Field(default="v1", min_length=1, max_length=32)
    ai_provider: str = Field(default="openai", alias="AI_PROVIDER", min_length=1, max_length=64)
    ai_model: str = Field(default="gpt-4o-mini", alias="AI_MODEL", min_length=1, max_length=120)
    ai_api_key: str = Field(default="", alias="OPENAI_API_KEY", max_length=512)
    ai_base_url: str = Field(default="https://api.openai.com/v1", alias="AI_BASE_URL", max_length=2_048)
    ai_timeout_seconds: float = Field(default=20.0, gt=0, le=60)
    ai_retry_count: int = Field(default=1, ge=0, le=3)
    log_format: str = "json"
    worker_heartbeat_interval_seconds: int = Field(default=30, ge=5, le=600)
    worker_stale_seconds: int = Field(default=120, ge=15, le=3600)
    error_event_retention_days: int = Field(default=90, ge=1, le=3650)

    @classmethod
    def from_env(cls) -> "Settings":
        app_env = os.getenv("APP_ENV", "development")
        app_env_name = app_env.strip().lower()
        auth_mode = resolve_auth_mode(app_env, os.getenv("AUTH_MODE"))
        secure_deployment = auth_mode in {"staging", "production"}
        production = auth_mode == "production"
        database_url = os.getenv("DATABASE_URL", "").strip()
        if secure_deployment and not database_url:
            if production:
                raise ValueError("DATABASE_URL must be configured in production.")
            raise ValueError("DATABASE_URL must be configured in staging.")
        if secure_deployment and not database_url.lower().startswith(("postgresql://", "postgresql+psycopg://")):
            deployment_name = "Production" if production else "Staging"
            raise ValueError(f"{deployment_name} DATABASE_URL must use PostgreSQL with the psycopg driver.")
        database_ssl_root_cert = os.getenv("DATABASE_SSL_ROOT_CERT", "").strip() or None
        if secure_deployment:
            validate_production_database_tls(database_url, database_ssl_root_cert)
        rate_limit_redis_url = os.getenv("RATE_LIMIT_REDIS_URL", "").strip() or None
        rate_limit_key_secret = os.getenv("RATE_LIMIT_KEY_SECRET", "")
        forwarded_allow_ips = os.getenv("FORWARDED_ALLOW_IPS", "").strip()
        trusted_proxy_ips = parse_forwarded_allow_ips(
            forwarded_allow_ips,
            production=secure_deployment,
        )
        registration_env = os.getenv("AUTH_REGISTRATION_ENABLED", "").strip().lower()
        cookie_secure_env = os.getenv("AUTH_COOKIE_SECURE", "").strip().lower()
        cors_origins_env = os.getenv("CORS_ORIGINS", "")
        if secure_deployment and not cors_origins_env.strip():
            raise ValueError("CORS_ORIGINS must be configured for staging and production.")
        cors_origins = parse_cors_origins(
            cors_origins_env or "http://localhost:3000",
            production=secure_deployment,
        )
        credential_encryption_keys = [
            key.strip()
            for key in os.getenv("CREDENTIAL_ENCRYPTION_KEYS", os.getenv("CREDENTIAL_ENCRYPTION_KEY", "")).split(",")
            if key.strip()
        ]
        if secure_deployment and not credential_encryption_keys:
            raise ValueError("CREDENTIAL_ENCRYPTION_KEYS must be configured for staging and production.")
        if secure_deployment:
            try:
                for key in credential_encryption_keys:
                    Fernet(key.encode("ascii"))
            except (ValueError, UnicodeEncodeError) as exc:
                raise ValueError("CREDENTIAL_ENCRYPTION_KEYS must contain valid Fernet keys.") from exc
        values = {
            "app_name": os.getenv("APP_NAME", "AtlasOps API"),
            "app_env": app_env_name,
            "auth_mode": auth_mode,
            "registration_enabled": (registration_env in {"1", "true", "yes"}) if registration_env else not production,
            "session_ttl_hours": int(os.getenv("AUTH_SESSION_TTL_HOURS", "12")),
            "session_cookie_secure": (
                True
                if secure_deployment
                else cookie_secure_env in {"1", "true", "yes"}
            ),
            "DATABASE_URL": database_url or "sqlite:///./atlasops.db",
            "DATABASE_SSL_ROOT_CERT": database_ssl_root_cert,
            "RATE_LIMIT_REDIS_URL": rate_limit_redis_url,
            "RATE_LIMIT_KEY_SECRET": rate_limit_key_secret,
            "forwarded_allow_ips": trusted_proxy_ips,
            "RATE_LIMIT_AUTH_LOGIN_LIMIT": int(os.getenv("RATE_LIMIT_AUTH_LOGIN_LIMIT", "10" if production else "10000")),
            "RATE_LIMIT_AUTH_LOGIN_WINDOW_SECONDS": int(os.getenv("RATE_LIMIT_AUTH_LOGIN_WINDOW_SECONDS", "60")),
            "RATE_LIMIT_AUTH_REGISTER_LIMIT": int(os.getenv("RATE_LIMIT_AUTH_REGISTER_LIMIT", "5" if production else "10000")),
            "RATE_LIMIT_AUTH_REGISTER_WINDOW_SECONDS": int(os.getenv("RATE_LIMIT_AUTH_REGISTER_WINDOW_SECONDS", "3600")),
            "RATE_LIMIT_AUTH_SESSION_LIMIT": int(os.getenv("RATE_LIMIT_AUTH_SESSION_LIMIT", "60" if production else "10000")),
            "RATE_LIMIT_AUTH_SESSION_WINDOW_SECONDS": int(os.getenv("RATE_LIMIT_AUTH_SESSION_WINDOW_SECONDS", "60")),
            "RATE_LIMIT_WEBHOOK_LIMIT": int(os.getenv("RATE_LIMIT_WEBHOOK_LIMIT", "60" if production else "10000")),
            "RATE_LIMIT_WEBHOOK_WINDOW_SECONDS": int(os.getenv("RATE_LIMIT_WEBHOOK_WINDOW_SECONDS", "60")),
            "RATE_LIMIT_WORKFLOW_LIMIT": int(os.getenv("RATE_LIMIT_WORKFLOW_LIMIT", "30" if production else "10000")),
            "RATE_LIMIT_WORKFLOW_WINDOW_SECONDS": int(os.getenv("RATE_LIMIT_WORKFLOW_WINDOW_SECONDS", "60")),
            "RATE_LIMIT_AI_WORKFLOW_LIMIT": int(os.getenv("RATE_LIMIT_AI_WORKFLOW_LIMIT", "5" if production else "10000")),
            "RATE_LIMIT_AI_WORKFLOW_WINDOW_SECONDS": int(os.getenv("RATE_LIMIT_AI_WORKFLOW_WINDOW_SECONDS", "60")),
            "RATE_LIMIT_EVALUATION_LIMIT": int(os.getenv("RATE_LIMIT_EVALUATION_LIMIT", "3" if production else "10000")),
            "RATE_LIMIT_EVALUATION_WINDOW_SECONDS": int(os.getenv("RATE_LIMIT_EVALUATION_WINDOW_SECONDS", "3600")),
            "cors_origins": cors_origins,
            "log_level": os.getenv("LOG_LEVEL", "INFO"),
            "worker_poll_interval_seconds": float(os.getenv("ATLASOPS_WORKER_POLL_SECONDS", "1")),
            "worker_lease_seconds": int(os.getenv("ATLASOPS_WORKER_LEASE_SECONDS", "900")),
            "worker_max_attempts": int(os.getenv("ATLASOPS_WORKER_MAX_ATTEMPTS", "3")),
            "worker_retry_base_delay_seconds": float(os.getenv("ATLASOPS_WORKER_RETRY_BASE_SECONDS", "1")),
            "worker_retry_max_delay_seconds": float(os.getenv("ATLASOPS_WORKER_RETRY_MAX_SECONDS", "30")),
            "scheduler_poll_interval_seconds": float(os.getenv("ATLASOPS_SCHEDULER_POLL_SECONDS", "30")),
            "credential_encryption_keys": credential_encryption_keys,
            "credential_encryption_key_version": os.getenv("CREDENTIAL_ENCRYPTION_KEY_VERSION", "v1"),
            "AI_PROVIDER": os.getenv("AI_PROVIDER", "openai"),
            "AI_MODEL": os.getenv("AI_MODEL", "gpt-4o-mini"),
            "OPENAI_API_KEY": os.getenv("OPENAI_API_KEY", ""),
            "AI_BASE_URL": os.getenv("AI_BASE_URL", "https://api.openai.com/v1"),
            "ai_timeout_seconds": float(os.getenv("ATLASOPS_AI_TIMEOUT_SECONDS", "20")),
            "ai_retry_count": int(os.getenv("ATLASOPS_AI_RETRY_COUNT", "1")),
            "log_format": os.getenv("ATLASOPS_LOG_FORMAT", "json").strip().lower(),
            "worker_heartbeat_interval_seconds": int(os.getenv("ATLASOPS_WORKER_HEARTBEAT_SECONDS", "30")),
            "worker_stale_seconds": int(os.getenv("ATLASOPS_WORKER_STALE_SECONDS", "120")),
            "error_event_retention_days": int(os.getenv("ATLASOPS_ERROR_RETENTION_DAYS", "90")),
        }
        return cls(**values)


settings = Settings.from_env()
