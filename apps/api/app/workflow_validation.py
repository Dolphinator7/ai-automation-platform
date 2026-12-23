from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

from pydantic import ValidationError

from app.actions.http_request import HttpRequestInput
from app.actions.ai import AIClassifyInput, AIExtractInput
from app.triggers.schedule import ScheduleConfig
from app.triggers.webhook_signatures import WebhookSignatureConfig

SUPPORTED_TRIGGER_TYPES = {"manual", "webhook", "schedule"}
SUPPORTED_STEP_TYPES = {"action", "HTTP_REQUEST", "AI_CLASSIFY", "AI_EXTRACT"}
MAX_STEPS = 25
VARIABLE_PATTERN = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")
SENSITIVE_FIELD_NAME = re.compile(r"(?:authorization|cookie|api[-_]?key|token|secret|password)", re.IGNORECASE)


def _contains_sensitive_field(value: object) -> bool:
    if isinstance(value, dict):
        return any(
            SENSITIVE_FIELD_NAME.search(str(key)) or _contains_sensitive_field(nested)
            for key, nested in value.items()
        )
    if isinstance(value, list):
        return any(_contains_sensitive_field(item) for item in value)
    return False


class WorkflowValidationError(ValueError):
    def __init__(self, message: str, errors: list[dict[str, str]] | None = None):
        self.errors = errors or [{"code": "WORKFLOW_INVALID", "path": "definition", "message": message}]
        super().__init__(message)


def validate_workflow_definition(definition: dict, *, validate_actions: bool = True) -> dict:
    if not isinstance(definition, dict):
        raise WorkflowValidationError("Workflow definition must be an object.")

    if "trigger" not in definition or "steps" not in definition:
        raise WorkflowValidationError("Workflow definition requires both trigger and steps.")

    trigger = definition["trigger"]
    if not isinstance(trigger, dict):
        raise WorkflowValidationError("Workflow trigger must be an object.")

    trigger_type = trigger.get("type")
    if trigger_type not in SUPPORTED_TRIGGER_TYPES:
        raise WorkflowValidationError("Unsupported workflow trigger type.")
    if trigger_type == "schedule":
        try:
            schedule_fields = {key: value for key, value in trigger.items() if key != "type"}
            ScheduleConfig.model_validate(schedule_fields)
        except ValidationError as exc:
            raise WorkflowValidationError("Schedule trigger configuration is invalid.") from exc
    signature = trigger.get("signature")
    if signature is not None:
        if trigger_type != "webhook" or not isinstance(signature, dict):
            raise WorkflowValidationError("Webhook signature configuration is invalid.")
        try:
            WebhookSignatureConfig.model_validate(signature)
        except ValidationError as exc:
            raise WorkflowValidationError("Webhook signature configuration is invalid.") from exc

    steps = definition["steps"]
    if not isinstance(steps, list) or not steps:
        raise WorkflowValidationError("Workflow must include at least one step.")

    if len(steps) > MAX_STEPS:
        raise WorkflowValidationError(f"Workflow exceeds the maximum supported step count of {MAX_STEPS}.")

    ids: set[str] = set()
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise WorkflowValidationError(f"Step at index {index} must be an object.")

        step_id = step.get("id")
        if not isinstance(step_id, str) or not step_id.strip():
            raise WorkflowValidationError(f"Step at index {index} is missing a valid id.")

        if step_id in ids:
            raise WorkflowValidationError(f"Duplicate step id detected: {step_id}")
        ids.add(step_id)

        step_type = step.get("type")
        if not isinstance(step_type, str) or step_type not in SUPPORTED_STEP_TYPES:
            raise WorkflowValidationError(
                f"Step '{step_id}' uses an unsupported type. Use a registered workflow action.",
                errors=[{
                    "code": "STEP_TYPE_UNSUPPORTED",
                    "path": f"steps[{index}].type",
                    "message": f"Step type '{step_type}' is not implemented. Use a registered workflow action.",
                }],
            )

        config = step.get("config", {})
        if config is None:
            raise WorkflowValidationError(f"Step '{step_id}' must include a configuration object.")
        if not isinstance(config, dict):
            raise WorkflowValidationError(f"Step '{step_id}' configuration must be an object.")

        approval = step.get("approval")
        if approval is not None:
            action_type_for_policy = step.get("action_type") or config.get("action_type") or step_type
            if not isinstance(approval, dict) or set(approval) - {"requires_approval", "risk_level", "reason", "expires_minutes"}:
                raise WorkflowValidationError(f"Step '{step_id}' approval policy is invalid.")
            if not isinstance(approval.get("requires_approval"), bool):
                raise WorkflowValidationError(f"Step '{step_id}' approval policy requires a boolean requires_approval field.")
            if str(action_type_for_policy).upper() not in {"HTTP_REQUEST", "SLACK_SEND_MESSAGE", "AI_CLASSIFY", "AI_EXTRACT"}:
                raise WorkflowValidationError(f"Step '{step_id}' action does not support approval policies.")
            if approval.get("risk_level", "MEDIUM") not in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
                raise WorkflowValidationError(f"Step '{step_id}' approval risk level is invalid.")
            if not isinstance(approval.get("reason", "This action requires human review under workflow configuration."), str) or len(approval.get("reason", "")) > 1000:
                raise WorkflowValidationError(f"Step '{step_id}' approval reason is invalid.")
            if not isinstance(approval.get("expires_minutes", 1440), int) or not 1 <= approval.get("expires_minutes", 1440) <= 10080:
                raise WorkflowValidationError(f"Step '{step_id}' approval expiry is invalid.")

        action_type = step.get("action_type") or config.get("action_type")
        is_http_request = step_type == "HTTP_REQUEST" or step_type == "action" and action_type == "HTTP_REQUEST"
        ai_action_type = step_type if step_type in {"AI_CLASSIFY", "AI_EXTRACT"} else action_type.upper() if step_type == "action" and isinstance(action_type, str) else None
        if ai_action_type in {"AI_CLASSIFY", "AI_EXTRACT"} and validate_actions:
            try:
                schema = AIClassifyInput if ai_action_type == "AI_CLASSIFY" else AIExtractInput
                schema.model_validate({key: value for key, value in config.items() if key != "action_type"})
            except ValidationError as exc:
                raise WorkflowValidationError(f"{ai_action_type} configuration is invalid for step '{step_id}'.") from exc
        if is_http_request:
            action_config = {key: value for key, value in config.items() if key != "action_type"}
            headers = action_config.get("headers", {})
            if not isinstance(headers, dict):
                raise WorkflowValidationError(f"HTTP_REQUEST headers are invalid for step '{step_id}'.")
            url = action_config.get("url")
            sensitive_url_parameter = False
            if isinstance(url, str):
                try:
                    parsed_url = urlsplit(url)
                    sensitive_url_parameter = bool(parsed_url.username or parsed_url.password) or any(
                        SENSITIVE_FIELD_NAME.search(name) for name, _value in parse_qsl(parsed_url.query, keep_blank_values=True)
                    )
                except ValueError:
                    pass
            sensitive_request_field = (
                any(SENSITIVE_FIELD_NAME.search(str(name)) for name in headers)
                or _contains_sensitive_field(action_config.get("query_params", {}))
                or _contains_sensitive_field(action_config.get("json_body"))
                or sensitive_url_parameter
            )
            if sensitive_request_field:
                raise WorkflowValidationError(f"HTTP_REQUEST step '{step_id}' must use a credential reference for sensitive request fields.")
            if validate_actions:
                try:
                    HttpRequestInput.model_validate(action_config)
                except ValidationError as exc:
                    raise WorkflowValidationError(f"HTTP_REQUEST configuration is invalid for step '{step_id}'.") from exc

    return definition


def validate_variable_references(definition: dict) -> list[dict[str, str]]:
    steps = definition.get("steps", [])
    prior_step_ids: set[str] = set()
    errors: list[dict[str, str]] = []

    def inspect(value: object, path: str, current_step: str | None) -> None:
        if isinstance(value, dict):
            for key, nested in value.items():
                inspect(nested, f"{path}.{key}", current_step)
        elif isinstance(value, list):
            for index, nested in enumerate(value):
                inspect(nested, f"{path}[{index}]", current_step)
        elif isinstance(value, str):
            matches = list(VARIABLE_PATTERN.finditer(value))
            if not matches:
                if "{{" in value or "}}" in value:
                    errors.append({"code": "VARIABLE_EXPRESSION_UNSUPPORTED", "path": path, "message": "Variable syntax is not supported."})
                return
            for match in matches:
                reference = match.group(1).split(".")
                root = reference[0]
                valid = False
                if root == "trigger" and len(reference) >= 2:
                    valid = all(reference[1:])
                elif root == "workflow" and len(reference) == 2 and reference[1] in {"id", "name", "version"}:
                    valid = True
                elif root == "steps" and len(reference) >= 3:
                    step_reference = reference[1]
                    valid = step_reference in prior_step_ids and step_reference != current_step and all(reference[2:])
                if not valid:
                    errors.append({"code": "VARIABLE_REFERENCE_INVALID", "path": path, "message": "Variable must reference trigger input, workflow metadata, or a prior step output."})

    inspect(definition.get("trigger", {}), "trigger", None)
    for step in steps:
        if not isinstance(step, dict):
            continue
        step_id = step.get("id")
        inspect(step.get("config", {}), f"steps.{step_id}.config", step_id if isinstance(step_id, str) else None)
        if isinstance(step_id, str):
            prior_step_ids.add(step_id)
    return errors
