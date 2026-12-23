from app.actions.credentials import CredentialProvider
from app.actions.http_request import HttpRequestAction
from app.actions.ai import AIClassifyAction, AIExtractAction
from app.ai.factory import create_default_ai_service
from app.actions.registry import ActionRegistry
from app.integrations.base import IntegrationRegistry
from app.integrations.defaults import create_default_integration_registry


class UnconfiguredIntegrationConnectionProvider:
    def resolve_credentials(self, *, tenant_id: str, connection_id: str, provider: str) -> dict[str, str]:
        raise LookupError("INTEGRATION_CONNECTION_UNAVAILABLE")

    def record_usage(self, *, tenant_id: str, connection_id: str, execution_id: str, action_type: str) -> None:
        raise LookupError("INTEGRATION_CONNECTION_UNAVAILABLE")


def create_default_action_registry(
    credential_provider: CredentialProvider | None = None,
    *,
    connection_provider=None,
    integration_registry: IntegrationRegistry | None = None,
    ai_service=None,
) -> ActionRegistry:
    integrations = integration_registry or create_default_integration_registry()
    connections = connection_provider or UnconfiguredIntegrationConnectionProvider()
    configured_ai_service = ai_service if ai_service is not None else create_default_ai_service()
    actions = [
        HttpRequestAction(credential_provider=credential_provider),
        AIClassifyAction(configured_ai_service),
        AIExtractAction(configured_ai_service),
    ]
    for catalog_item in integrations.catalog():
        if not catalog_item.available:
            continue
        provider = integrations.get(catalog_item.provider)
        contribute = getattr(provider, "create_actions", None)
        if callable(contribute):
            actions.extend(contribute(connections))
    return ActionRegistry(actions)
