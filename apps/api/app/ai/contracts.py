from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class StructuredAIRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=120)
    system_instruction: str = Field(min_length=1, max_length=4_000)
    user_input: str = Field(min_length=1, max_length=32_000)
    response_schema: dict[str, Any]
    correlation_id: str = Field(min_length=1, max_length=255)
    max_output_tokens: int = Field(default=1_000, ge=1, le=4_000)
    timeout_seconds: float = Field(default=20.0, gt=0, le=60)


class ProviderStructuredResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(max_length=32_000)
    model: str = Field(min_length=1, max_length=120)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class StructuredAIResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data: dict[str, Any]
    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=120)
    provider_version: str = Field(min_length=1, max_length=64)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    latency_ms: int = Field(ge=0)
    attempts: int = Field(ge=1)


class AIInvocationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    provider_version: str
    prompt_version: str
    correlation_id: str
    latency_ms: int = Field(ge=0)
    attempts: int = Field(ge=1)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
