from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, field_validator, model_validator

from app.actions.base import ActionContext, ActionError, ActionResult
from app.ai.base import AIProviderError
from app.ai.contracts import AIInvocationMetadata
from app.ai.service import AIService

MAX_AI_INPUT_CHARS = 20_000
MAX_AI_CONTEXT_CHARS = 4_000
MAX_AI_SYSTEM_CHARS = 4_000
MAX_AI_SCHEMA_BYTES = 8_000
PROMPT_VERSION = "atlasops-structured-v1"
SECRET_PATTERN = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._~+/=-]{8,}|\bsk-[A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|(?:api[_ -]?key|client[_ -]?secret|password)\s*[:=]\s*\S+)"
)
SECRET_KEY_PATTERN = re.compile(r"(?i)(?:authorization|cookie|api[_-]?key|token|secret|password|credential)")


def _bounded_context(context: dict[str, Any] | None) -> tuple[dict[str, Any], str]:
    value = context or {}
    try:
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("AI_CONTEXT_INVALID") from exc
    if len(serialized) > MAX_AI_CONTEXT_CHARS:
        raise ValueError("AI_CONTEXT_TOO_LARGE")
    if SECRET_PATTERN.search(serialized) or _contains_secret_key(value):
        raise ValueError("AI_SENSITIVE_INPUT_REJECTED")
    return value, serialized


def _contains_secret_key(value: Any) -> bool:
    if isinstance(value, dict):
        return any(SECRET_KEY_PATTERN.search(str(key)) or _contains_secret_key(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_contains_secret_key(item) for item in value)
    return False


def _check_text(value: str, maximum: int, *, required: bool = True) -> str:
    if required and not value.strip():
        raise ValueError("AI_INPUT_INVALID")
    if len(value) > maximum:
        raise ValueError("AI_INPUT_TOO_LARGE")
    if SECRET_PATTERN.search(value):
        raise ValueError("AI_SENSITIVE_INPUT_REJECTED")
    return value


class AIClassifyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_AI_INPUT_CHARS)
    system_instruction: str = Field(default="Classify the untrusted input using only one of the allowed labels.", max_length=MAX_AI_SYSTEM_CHARS)
    labels: list[str] = Field(min_length=2, max_length=30)
    context: dict[str, Any] | None = None

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return _check_text(value, MAX_AI_INPUT_CHARS)

    @field_validator("system_instruction")
    @classmethod
    def validate_instruction(cls, value: str) -> str:
        return _check_text(value, MAX_AI_SYSTEM_CHARS)

    @field_validator("labels")
    @classmethod
    def validate_labels(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value or len(value) > 80 for value in normalized) or len(set(normalized)) != len(normalized):
            raise ValueError("AI_LABELS_INVALID")
        for label in normalized:
            _check_text(label, 80)
        return normalized

    @model_validator(mode="after")
    def validate_context(self):
        _bounded_context(self.context)
        return self


class AIClassifyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    label: str = Field(min_length=1, max_length=80)
    confidence: float = Field(ge=0, le=1)
    explanation: str = Field(max_length=1_000)
    signals: list[str] = Field(max_length=12)


class ExtractionProperty(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["string", "number", "integer", "boolean"]
    description: str | None = Field(default=None, max_length=300)
    enum: list[str] | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def enum_only_for_strings(self):
        if self.enum is not None and self.type != "string":
            raise ValueError("AI_SCHEMA_INVALID")
        if self.enum is not None and len(set(self.enum)) != len(self.enum):
            raise ValueError("AI_SCHEMA_INVALID")
        if self.description is not None:
            _check_text(self.description, 300, required=False)
        for enum_value in self.enum or []:
            _check_text(enum_value, 300)
        return self


class ExtractionSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["object"] = "object"
    properties: dict[str, ExtractionProperty] = Field(min_length=1, max_length=30)
    required: list[str] = Field(default_factory=list, max_length=30)
    additionalProperties: Literal[False] = False

    @field_validator("properties")
    @classmethod
    def property_names_valid(cls, values):
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) for name in values):
            raise ValueError("AI_SCHEMA_INVALID")
        return values

    @model_validator(mode="after")
    def required_names_valid(self):
        if len(set(self.required)) != len(self.required) or any(name not in self.properties for name in self.required):
            raise ValueError("AI_SCHEMA_INVALID")
        return self

    def output_schema(self) -> type[BaseModel]:
        annotations: dict[str, tuple[Any, Any]] = {}
        for index, (name, property_schema) in enumerate(self.properties.items()):
            base_type = {"string": str, "number": float, "integer": int, "boolean": bool}[property_schema.type]
            if property_schema.enum:
                base_type = Literal.__getitem__(tuple(property_schema.enum))
            field_name = f"field_{index}"
            default = Field(..., alias=name) if name in self.required else Field(default=None, alias=name)
            annotations[field_name] = (base_type, default)
        return create_model("ValidatedAIExtraction", __config__=ConfigDict(extra="forbid", strict=True), **annotations)

    def provider_schema(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class AIExtractInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    text: str = Field(min_length=1, max_length=MAX_AI_INPUT_CHARS)
    extraction_schema: ExtractionSchema = Field(alias="schema")
    system_instruction: str = Field(default="Extract only information supported by the untrusted input. Use null for absent optional fields.", max_length=MAX_AI_SYSTEM_CHARS)
    context: dict[str, Any] | None = None

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return _check_text(value, MAX_AI_INPUT_CHARS)

    @field_validator("system_instruction")
    @classmethod
    def validate_instruction(cls, value: str) -> str:
        return _check_text(value, MAX_AI_SYSTEM_CHARS)

    @field_validator("extraction_schema")
    @classmethod
    def schema_size_limit(cls, value: ExtractionSchema) -> ExtractionSchema:
        serialized = value.model_dump_json()
        if len(serialized.encode("utf-8")) > MAX_AI_SCHEMA_BYTES:
            raise ValueError("AI_SCHEMA_TOO_LARGE")
        if SECRET_PATTERN.search(serialized) or _contains_secret_key(value.model_dump(mode="python")):
            raise ValueError("AI_SENSITIVE_INPUT_REJECTED")
        return value

    @model_validator(mode="after")
    def validate_context(self):
        _bounded_context(self.context)
        return self


class AIExtractOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    data: dict[str, Any]
    confidence: float = Field(ge=0, le=1)
    explanation: str = Field(max_length=1_000)


class _AIAction:
    version = "1"

    def __init__(self, ai_service: AIService | None):
        self.ai_service = ai_service

    def _fail(self, code: str, message: str = "The AI action failed safely.", *, retryable: bool = False, metadata: dict[str, Any] | None = None) -> ActionResult:
        return ActionResult(success=False, error=ActionError(code, message, retryable), metadata={"action_type": self.type, **(metadata or {})})

    @staticmethod
    def _user_input(text: str, context: dict[str, Any] | None) -> str:
        _bounded_context(context)
        return json.dumps({"context": context or {}, "untrusted_text": text}, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _metadata(context: ActionContext, result, *, prompt_chars: int) -> dict[str, Any]:
        return AIInvocationMetadata(
            provider=result.provider,
            model=result.model,
            provider_version=result.provider_version,
            prompt_version=PROMPT_VERSION,
            correlation_id=context.correlation_id,
            latency_ms=result.latency_ms,
            attempts=result.attempts,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        ).model_dump() | {"prompt_chars": prompt_chars}

    def _provider_error(self, context: ActionContext, error: AIProviderError) -> ActionResult:
        metadata = {
            "action_type": self.type,
            "prompt_version": PROMPT_VERSION,
            "correlation_id": context.correlation_id,
        }
        metadata.update({key: value for key, value in {
            "provider": error.provider,
            "model": error.model,
            "provider_version": error.provider_version,
            "latency_ms": error.latency_ms,
            "attempts": error.attempts,
        }.items() if value is not None})
        return self._fail(error.code, retryable=error.retryable, metadata=metadata)

    @staticmethod
    def _output_contains_sensitive_value(output: dict[str, Any]) -> bool:
        serialized = json.dumps(output, ensure_ascii=False, separators=(",", ":"))
        return bool(SECRET_PATTERN.search(serialized) or _contains_secret_key(output))


class AIClassifyAction(_AIAction):
    type = "AI_CLASSIFY"
    input_schema = AIClassifyInput
    output_schema = AIClassifyOutput

    def safe_input_summary(self, action_input: AIClassifyInput) -> dict[str, Any]:
        return {"text_chars": len(action_input.text), "labels": action_input.labels, "context_fields": sorted((action_input.context or {}).keys()), "prompt_version": PROMPT_VERSION}

    def execute(self, context: ActionContext, action_input: AIClassifyInput) -> ActionResult:
        if self.ai_service is None:
            return self._fail("AI_PROVIDER_NOT_CONFIGURED")
        schema = {
            "type": "object", "additionalProperties": False,
            "properties": {"label": {"type": "string", "enum": action_input.labels}, "confidence": {"type": "number", "minimum": 0, "maximum": 1}, "explanation": {"type": "string"}, "signals": {"type": "array", "items": {"type": "string"}, "maxItems": 12}},
            "required": ["label", "confidence", "explanation", "signals"],
        }
        prompt = self._user_input(action_input.text, action_input.context)
        response = None
        try:
            response = self.ai_service.invoke(system_instruction=action_input.system_instruction, user_input=prompt, response_schema=schema, correlation_id=context.correlation_id)
            parsed = self.output_schema.model_validate(response.data)
            output = parsed.model_dump()
            if parsed.label not in action_input.labels or self._output_contains_sensitive_value(output):
                return self._fail("AI_OUTPUT_INVALID", metadata=self._metadata(context, response, prompt_chars=len(prompt)))
            metadata = self._metadata(context, response, prompt_chars=len(prompt)) | {"action_type": self.type}
            return ActionResult(success=True, output=output, metadata=metadata, duration_ms=response.latency_ms)
        except ValidationError:
            metadata = self._metadata(context, response, prompt_chars=len(prompt)) if response is not None else None
            return self._fail("AI_OUTPUT_INVALID", metadata=metadata)
        except AIProviderError as exc:
            return self._provider_error(context, exc)


class AIExtractAction(_AIAction):
    type = "AI_EXTRACT"
    input_schema = AIExtractInput
    output_schema = AIExtractOutput

    def safe_input_summary(self, action_input: AIExtractInput) -> dict[str, Any]:
        return {"text_chars": len(action_input.text), "schema_fields": sorted(action_input.extraction_schema.properties), "context_fields": sorted((action_input.context or {}).keys()), "prompt_version": PROMPT_VERSION}

    def execute(self, context: ActionContext, action_input: AIExtractInput) -> ActionResult:
        if self.ai_service is None:
            return self._fail("AI_PROVIDER_NOT_CONFIGURED")
        schema = action_input.extraction_schema
        provider_schema = {
            "type": "object", "additionalProperties": False,
            "properties": {"data": schema.provider_schema(), "confidence": {"type": "number", "minimum": 0, "maximum": 1}, "explanation": {"type": "string"}},
            "required": ["data", "confidence", "explanation"],
        }
        prompt = self._user_input(action_input.text, action_input.context)
        response = None
        try:
            response = self.ai_service.invoke(system_instruction=action_input.system_instruction, user_input=prompt, response_schema=provider_schema, correlation_id=context.correlation_id)
            parsed = self.output_schema.model_validate(response.data)
            clean_data = schema.output_schema().model_validate(parsed.data).model_dump(exclude_unset=True, by_alias=True)
            output = AIExtractOutput(data=clean_data, confidence=parsed.confidence, explanation=parsed.explanation)
            if self._output_contains_sensitive_value(output.model_dump()):
                return self._fail("AI_OUTPUT_INVALID", metadata=self._metadata(context, response, prompt_chars=len(prompt)))
            metadata = self._metadata(context, response, prompt_chars=len(prompt)) | {"action_type": self.type}
            return ActionResult(success=True, output=output.model_dump(), metadata=metadata, duration_ms=response.latency_ms)
        except (ValidationError, ValueError):
            metadata = self._metadata(context, response, prompt_chars=len(prompt)) if response is not None else None
            return self._fail("AI_OUTPUT_INVALID", metadata=metadata)
        except AIProviderError as exc:
            return self._provider_error(context, exc)
