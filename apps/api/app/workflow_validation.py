from __future__ import annotations

SUPPORTED_TRIGGER_TYPES = {"manual", "webhook", "schedule", "event"}
SUPPORTED_STEP_TYPES = {"transform", "condition", "notification", "webhook", "ai", "approval"}
MAX_STEPS = 25


class WorkflowValidationError(ValueError):
    pass


def validate_workflow_definition(definition: dict) -> dict:
    if not isinstance(definition, dict):
        raise WorkflowValidationError("Workflow definition must be an object.")

    if "trigger" not in definition or "steps" not in definition:
        raise WorkflowValidationError("Workflow definition requires both trigger and steps.")

    trigger = definition["trigger"]
    if not isinstance(trigger, dict):
        raise WorkflowValidationError("Workflow trigger must be an object.")

    trigger_type = trigger.get("type")
    if trigger_type not in SUPPORTED_TRIGGER_TYPES:
        raise WorkflowValidationError(f"Unsupported trigger type: {trigger_type}")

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
        if step_type not in SUPPORTED_STEP_TYPES:
            raise WorkflowValidationError(f"Unsupported step type '{step_type}' for step '{step_id}'.")

        config = step.get("config", {})
        if config is None:
            raise WorkflowValidationError(f"Step '{step_id}' must include a configuration object.")
        if not isinstance(config, dict):
            raise WorkflowValidationError(f"Step '{step_id}' configuration must be an object.")

    return definition
