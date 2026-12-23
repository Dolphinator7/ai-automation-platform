from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvaluationCaseDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_key: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_.:-]+$")
    input: dict[str, Any]
    expected_output: dict[str, Any]
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvaluationDatasetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    task_type: Literal["CLASSIFICATION", "EXTRACTION"]
    cases: list[EvaluationCaseDefinition] = Field(min_length=1, max_length=20)


class EvaluationDatasetVersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cases: list[EvaluationCaseDefinition] = Field(min_length=1, max_length=20)


class EvaluationRunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_version_id: str = Field(min_length=1, max_length=64)


class EvaluationQualityGateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation_run_id: str = Field(min_length=1, max_length=64)
    minimum_score: float = Field(ge=0, le=1, allow_inf_nan=False)

