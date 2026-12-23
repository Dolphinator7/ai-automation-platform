from app.integrations.base import IntegrationCatalogEntry, IntegrationRegistry
from app.integrations.slack import SlackIntegration


class CatalogOnlyIntegration:
    def __init__(self, catalog: IntegrationCatalogEntry):
        self.catalog = catalog

    def test_connection(self, credentials: dict[str, str], configuration: dict) -> None:
        raise LookupError("INTEGRATION_NOT_AVAILABLE")

    def normalize_event(self, event: dict) -> dict:
        raise LookupError("INTEGRATION_NOT_AVAILABLE")


def create_default_integration_registry() -> IntegrationRegistry:
    return IntegrationRegistry([
        SlackIntegration(),
        CatalogOnlyIntegration(IntegrationCatalogEntry("GOOGLE_SHEETS", "Google Sheets", "Read and write spreadsheet data.", ("actions:append_row",), False, "planned", "oauth2")),
        CatalogOnlyIntegration(IntegrationCatalogEntry("HUBSPOT", "HubSpot", "Connect CRM contacts and company data.", ("actions:create_contact",), False, "planned", "oauth2")),
        CatalogOnlyIntegration(IntegrationCatalogEntry("GMAIL", "Gmail", "Connect mailbox and email workflows.", ("actions:send_email",), False, "planned", "oauth2")),
        CatalogOnlyIntegration(IntegrationCatalogEntry("SALESFORCE", "Salesforce", "Connect CRM leads and records.", ("actions:create_lead",), False, "planned", "oauth2")),
    ])
