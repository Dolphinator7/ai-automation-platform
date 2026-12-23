from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class ActionContext:
    tenant_id: str
    execution_id: str
    workflow_id: str
    workflow_version_id: str
    node_id: str
    correlation_id: str
    trigger: Any
    step_outputs: dict[str, Any] = field(default_factory=dict)
    workflow: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ActionError:
    code: str
    message: str
    retryable: bool = False


@dataclass(frozen=True, slots=True)
class ActionResult:
    success: bool
    output: dict[str, Any] = field(default_factory=dict)
    error: ActionError | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    retry_count: int = 0
    status_code: int | None = None


class Action(Protocol):
    type: str
    version: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]

    def execute(self, context: ActionContext, action_input: BaseModel) -> ActionResult: ...
