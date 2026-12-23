from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.services.credential_service import CredentialService
from app.triggers.base import WebhookSignatureVerifier


class WebhookSignatureConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["hmac_sha256"]
    credential_id: str = Field(min_length=1, max_length=120)
    secret_header: str = Field(default="X-Webhook-Secret", pattern=r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}$")
    signature_header: str = Field(default="X-Atlas-Signature", pattern=r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}$")
    timestamp_header: str = Field(default="X-Atlas-Timestamp", pattern=r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}$")


class CredentialHMACSHA256Verifier:
    def __init__(self, credential_service: CredentialService, *, max_age_seconds: int = 300, clock=time.time):
        self.credential_service = credential_service
        self.max_age_seconds = max(30, max_age_seconds)
        self.clock = clock

    def verify(self, *, tenant_id: str, configuration: dict[str, Any], raw_body: bytes, headers: Any) -> bool:
        try:
            config = WebhookSignatureConfig.model_validate(configuration)
        except ValidationError:
            return False
        timestamp = headers.get(config.timestamp_header)
        signature = headers.get(config.signature_header)
        if not isinstance(timestamp, str) or not timestamp.isdigit() or not isinstance(signature, str):
            return False
        if abs(self.clock() - int(timestamp)) > self.max_age_seconds:
            return False
        try:
            secret_material = self.credential_service.resolve(tenant_id=tenant_id, credential_id=config.credential_id)
            secret = next(value for key, value in secret_material.items() if key.lower() == config.secret_header.lower())
        except (LookupError, StopIteration, ValueError):
            return False
        expected = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + raw_body, hashlib.sha256).hexdigest()
        supplied = signature.removeprefix("sha256=")
        return hmac.compare_digest(expected, supplied)


def create_webhook_signature_verifier(credential_service: CredentialService) -> WebhookSignatureVerifier:
    return CredentialHMACSHA256Verifier(credential_service)
