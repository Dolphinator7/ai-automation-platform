from __future__ import annotations

import json
import logging
import os
import re
from contextvars import ContextVar
from datetime import datetime, timezone

correlation_context: ContextVar[str | None] = ContextVar("correlation_id", default=None)
tenant_context: ContextVar[str | None] = ContextVar("tenant_id", default=None)
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_SECRET = re.compile(r"(?i)(bearer\s+\S+|\bsk-[A-Za-z0-9_-]{12,}|(?:authorization|set-cookie|cookie|api[_ -]?key|password|secret|token)\s*[:=]\s*\S+)")
_FIELDS = ("event_type", "event", "service", "environment", "correlation_id", "tenant_id", "execution_id", "workflow_id", "step_id", "duration_ms", "status", "error_code", "worker_id", "job_id", "attempt", "retryable", "category", "provider", "action_type")


def safe_identifier(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if _SAFE_ID.fullmatch(text) and not _SECRET.search(text) else "REDACTED"


class StructuredJsonFormatter(logging.Formatter):
    """Small provider-neutral JSON formatter with an explicit safe field allowlist."""

    def format(self, record: logging.LogRecord) -> str:
        raw_message = record.getMessage()
        message = _SECRET.sub("[REDACTED]", raw_message)[:500] if re.fullmatch(r"[a-z][a-z0-9_.-]{0,120}", raw_message) else "Application event"
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "service": "atlasops-api",
            "environment": os.getenv("APP_ENV", "development"),
            "message": message,
            "correlation_id": correlation_context.get(),
        }
        for field in _FIELDS:
            value = getattr(record, field, None)
            if value is not None and isinstance(value, (str, int, float, bool)):
                payload[field] = safe_identifier(value) if isinstance(value, str) else value
        tenant_id = tenant_context.get()
        if tenant_id:
            payload["tenant_id"] = safe_identifier(tenant_id)
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


class SafeHumanFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        safe = json.loads(StructuredJsonFormatter().format(record))
        event = safe.get("event_type", safe.get("event", ""))
        return f"{safe['timestamp']} {safe['level']} {event} {safe['message']}"


def configure_logging(level: str = "INFO", *, format: str = "json") -> None:
    handler = logging.StreamHandler()
    if format == "json":
        handler.setFormatter(StructuredJsonFormatter())
    else:
        handler.setFormatter(SafeHumanFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
