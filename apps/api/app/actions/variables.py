from __future__ import annotations

import re
from typing import Any

from app.actions.base import ActionContext


EXPRESSION_PATTERN = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")


class VariableResolutionError(ValueError):
    pass


def resolve_variables(value: Any, context: ActionContext) -> Any:
    if isinstance(value, dict):
        return {key: resolve_variables(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_variables(item, context) for item in value]
    if not isinstance(value, str):
        return value

    matches = list(EXPRESSION_PATTERN.finditer(value))
    if not matches:
        if "{{" in value or "}}" in value:
            raise VariableResolutionError("VARIABLE_EXPRESSION_UNSUPPORTED")
        return value

    if len(matches) == 1 and matches[0].span() == (0, len(value)):
        return _resolve_path(matches[0].group(1), context)

    resolved = value
    for match in reversed(matches):
        item = _resolve_path(match.group(1), context)
        if isinstance(item, (dict, list)):
            raise VariableResolutionError("VARIABLE_COMPOSITE_INTERPOLATION_UNSUPPORTED")
        resolved = resolved[: match.start()] + str(item) + resolved[match.end() :]
    if "{{" in resolved or "}}" in resolved:
        raise VariableResolutionError("VARIABLE_EXPRESSION_UNSUPPORTED")
    return resolved


def _resolve_path(path: str, context: ActionContext) -> Any:
    segments = path.split(".")
    if segments[0] == "trigger":
        value: Any = context.trigger
        segments = segments[1:]
    elif segments[0] == "steps" and len(segments) >= 3:
        value = context.step_outputs.get(segments[1])
        segments = segments[2:]
    elif segments[0] == "workflow" and len(segments) >= 2:
        value = context.workflow
        segments = segments[1:]
    else:
        raise VariableResolutionError("VARIABLE_EXPRESSION_UNSUPPORTED")

    if not segments:
        raise VariableResolutionError("VARIABLE_EXPRESSION_UNSUPPORTED")
    for segment in segments:
        if not isinstance(value, dict) or segment not in value:
            raise VariableResolutionError("VARIABLE_NOT_FOUND")
        value = value[segment]
    return value
