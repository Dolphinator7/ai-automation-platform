from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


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
    definition: WorkflowDefinition


class WorkflowExecutionRequest(BaseModel):
    trigger_type: str = Field(default="manual")
    idempotency_key: str | None = None


class WorkflowExecutionRetryRequest(BaseModel):
    reason: str | None = None


class WebhookExecutionResponse(BaseModel):
    execution_id: str
    workflow_id: str
    workflow_version: int
    status: str
    correlation_id: str
    idempotency_key: str | None = None


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: dict[str, Any] = Field(default_factory=dict)
