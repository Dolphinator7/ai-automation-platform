from __future__ import annotations

from typing import Protocol
import re

from pydantic import BaseModel, ConfigDict, Field

from app.actions.base import ActionContext, ActionError, ActionResult
from app.integrations.slack import IntegrationProviderError, SlackIntegration


class IntegrationConnectionProvider(Protocol):
    def resolve_credentials(self, *, tenant_id: str, connection_id: str, provider: str) -> dict[str, str]: ...

    def record_usage(self, *, tenant_id: str, connection_id: str, execution_id: str, action_type: str) -> None: ...


class SlackSendMessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: str = Field(min_length=1, max_length=120)
    channel: str = Field(min_length=1, max_length=255)
    message: str = Field(min_length=1, max_length=40000)


class SlackSendMessageOutput(BaseModel):
    message_id: str
    status: str


class SlackSendMessageAction:
    type = "SLACK_SEND_MESSAGE"
    version = "1"
    input_schema = SlackSendMessageInput
    output_schema = SlackSendMessageOutput

    def __init__(self, integration: SlackIntegration, connection_provider: IntegrationConnectionProvider):
        self.integration = integration
        self.connection_provider = connection_provider

    @staticmethod
    def safe_input_summary(action_input: BaseModel) -> dict:
        parsed = SlackSendMessageInput.model_validate(action_input.model_dump())
        return {
            "action_type": "SLACK_SEND_MESSAGE",
            "connection_id": parsed.connection_id,
            "channel": parsed.channel,
            "message_present": bool(parsed.message),
            "message_length": len(parsed.message),
            "message_preview": re.sub(r"(?i)(bearer\s+\S+|(?:api[_ -]?key|token|secret|password)\s*[:=]\s*\S+)", "[REDACTED]", parsed.message)[:500],
        }

    def execute(self, context: ActionContext, action_input: BaseModel) -> ActionResult:
        parsed = SlackSendMessageInput.model_validate(action_input.model_dump())
        try:
            credentials = self.connection_provider.resolve_credentials(
                tenant_id=context.tenant_id,
                connection_id=parsed.connection_id,
                provider="SLACK",
            )
            message_id = self.integration.send_message(credentials, channel=parsed.channel, message=parsed.message)
            self.connection_provider.record_usage(
                tenant_id=context.tenant_id,
                connection_id=parsed.connection_id,
                execution_id=context.execution_id,
                action_type=self.type,
            )
        except IntegrationProviderError as exc:
            return ActionResult(
                success=False,
                error=ActionError(exc.code, "Slack could not complete the requested action."),
                metadata={"action_type": self.type, "action_version": self.version},
            )
        except Exception:
            return ActionResult(
                success=False,
                error=ActionError("INTEGRATION_CONNECTION_UNAVAILABLE", "The Slack connection is unavailable."),
                metadata={"action_type": self.type, "action_version": self.version},
            )
        return ActionResult(
            success=True,
            output=self.output_schema(message_id=message_id, status="sent").model_dump(),
            metadata={"action_type": self.type, "action_version": self.version},
        )
