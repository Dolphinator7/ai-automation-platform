from __future__ import annotations

from typing import Any

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class WorkflowDefinition(BaseModel):
    trigger: dict[str, Any] = Field(..., description="Workflow trigger definition")
    steps: list[dict[str, Any]] = Field(..., description="Workflow steps")

    @classmethod
    def validate_definition(cls, v: Any) -> Any:
        if not isinstance(v, dict):
            raise ValueError("Workflow definition must be an object.")
        return v


class WorkflowCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    definition: WorkflowDefinition


class WorkflowVersionRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    definition: WorkflowDefinition


class WorkflowDraftUpdateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    definition: WorkflowDefinition


class WorkflowExecutionRequest(BaseModel):
    trigger_type: str = Field(default="manual")
    idempotency_key: str | None = None
    payload: dict[str, Any] | list[Any] | None = None


class WorkflowExecutionRetryRequest(BaseModel):
    reason: str | None = None


class ManualTriggerRequest(BaseModel):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)
    payload: dict[str, Any] | list[Any] | None = None


class IntegrationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    credential_id: str = Field(min_length=1, max_length=120)
    configuration: dict[str, Any] = Field(default_factory=dict)


class IntegrationUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=160)
    credential_id: str | None = Field(default=None, min_length=1, max_length=120)
    configuration: dict[str, Any] | None = None


class CredentialCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    provider: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=2000)
    secret: dict[str, str] = Field(min_length=1, max_length=50)

    @field_validator("secret")
    @classmethod
    def validate_secret_material(cls, secret: dict[str, str]) -> dict[str, str]:
        header_name = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}$")
        forbidden = {"host", "content-length", "connection", "transfer-encoding", "proxy-connection"}
        if any(
            header_name.fullmatch(name) is None
            or name.lower() in forbidden
            or name.lower().startswith("proxy-")
            or not value
            or len(value) > 8192
            for name, value in secret.items()
        ):
            raise ValueError("Credential material is invalid.")
        return secret


class CredentialRotateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    secret: dict[str, str] = Field(min_length=1, max_length=50)

    @field_validator("secret")
    @classmethod
    def validate_secret_material(cls, secret: dict[str, str]) -> dict[str, str]:
        return CredentialCreateRequest.validate_secret_material(secret)


class CredentialUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=160)
    provider: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=2000)


class WebhookExecutionResponse(BaseModel):
    execution_id: str
    workflow_id: str
    workflow_version: int
    status: str
    correlation_id: str
    created_at: str
    idempotency_key: str | None = None


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: dict[str, Any] = Field(default_factory=dict)
