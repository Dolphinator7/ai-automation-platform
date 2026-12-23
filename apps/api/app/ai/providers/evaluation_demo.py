from __future__ import annotations

import json
import re

from app.ai.contracts import ProviderStructuredResponse, StructuredAIRequest


class EvaluationDemoProvider:
    """Deterministic synthetic-data provider for local evaluation demos only."""

    name = "DEMO"
    version = "synthetic-v1"

    def generate_structured(self, request: StructuredAIRequest) -> ProviderStructuredResponse:
        try:
            user = json.loads(request.user_input)
            text = str(user.get("untrusted_text", ""))
        except (TypeError, ValueError):
            text = ""
        schema = request.response_schema
        if "label" in schema.get("properties", {}):
            labels = schema.get("properties", {}).get("label", {}).get("enum", [])
            normalized = text.casefold()
            picked = next((label for label in labels if str(label).casefold() in normalized), None)
            if picked is None:
                preferred = "HIGH_PRIORITY" if any(word in normalized for word in ("urgent", "outage", "critical")) else "NORMAL"
                picked = preferred if preferred in labels else (labels[0] if labels else "")
            payload = {"label": picked, "confidence": 0.99, "explanation": "Deterministic local demonstration result.", "signals": ["synthetic_demo"]}
        else:
            inner = schema.get("properties", {}).get("data", {})
            props = inner.get("properties", {})
            data: dict[str, object] = {}
            for key, spec in props.items():
                match = re.search(rf"(?:^|[;,\s]){re.escape(key)}\s*=\s*([^;,]+)", text, re.IGNORECASE)
                if match:
                    data[key] = match.group(1).strip()
                elif key in inner.get("required", []):
                    data[key] = ""
            payload = {"data": data, "confidence": 0.99, "explanation": "Deterministic local demonstration result."}
        return ProviderStructuredResponse(content=json.dumps(payload), model=request.model, input_tokens=0, output_tokens=0)
