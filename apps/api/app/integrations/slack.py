from __future__ import annotations

from typing import Any

import httpx

from app.integrations.base import IntegrationCatalogEntry


class IntegrationProviderError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class SlackIntegration:
    catalog = IntegrationCatalogEntry(
        provider="SLACK",
        name="Slack",
        description="Send messages to Slack channels.",
        capabilities=("actions:send_message", "connections:test"),
        available=True,
        version="1",
        authentication_type="bot_token",
    )

    def __init__(self, transport: httpx.BaseTransport | None = None, base_url: str = "https://slack.com/api"):
        self.transport = transport
        self.base_url = base_url.rstrip("/")

    def test_connection(self, credentials: dict[str, str], configuration: dict[str, Any]) -> None:
        self._call("auth.test", credentials, {})

    def send_message(self, credentials: dict[str, str], *, channel: str, message: str) -> str:
        result = self._call("chat.postMessage", credentials, {"channel": channel, "text": message})
        message_id = result.get("ts")
        if not isinstance(message_id, str) or not message_id:
            raise IntegrationProviderError("SLACK_RESPONSE_INVALID")
        return message_id

    def normalize_event(self, event: dict[str, Any]) -> dict[str, Any]:
        event_type = event.get("type")
        event_data = event.get("event")
        if not isinstance(event_type, str) or not isinstance(event_data, dict):
            raise IntegrationProviderError("INTEGRATION_EVENT_INVALID")
        return {"provider": "SLACK", "type": event_type, "event": event_data}

    def create_actions(self, connection_provider):
        from app.integrations.slack_action import SlackSendMessageAction

        return [SlackSendMessageAction(self, connection_provider)]

    def _call(self, method: str, credentials: dict[str, str], payload: dict[str, str]) -> dict[str, Any]:
        authorization = next((value for key, value in credentials.items() if key.lower() == "authorization"), None)
        if not authorization:
            raise IntegrationProviderError("SLACK_CREDENTIAL_INVALID")
        try:
            with httpx.Client(transport=self.transport, timeout=httpx.Timeout(10.0), trust_env=False) as client:
                response = client.post(
                    f"{self.base_url}/{method}",
                    headers={"Authorization": authorization, "Content-Type": "application/json; charset=utf-8"},
                    json=payload,
                )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise IntegrationProviderError("SLACK_PROVIDER_UNAVAILABLE") from exc
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise IntegrationProviderError("SLACK_PROVIDER_REJECTED")
        return data
