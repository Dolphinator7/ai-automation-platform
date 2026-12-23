from app.ai.providers.openai_compatible import OpenAICompatibleProvider
from app.ai.registry import AIProviderRegistry
from app.ai.service import AIService
from app.config import settings


def create_default_ai_service() -> AIService:
    try:
        provider = OpenAICompatibleProvider(api_key=settings.ai_api_key, base_url=settings.ai_base_url)
        registry = AIProviderRegistry([provider])
    except ValueError:
        # Keep non-AI workflows available when optional provider configuration is invalid.
        registry = AIProviderRegistry()
    return AIService(
        registry,
        provider_name=settings.ai_provider,
        model=settings.ai_model,
        timeout_seconds=settings.ai_timeout_seconds,
        max_retries=settings.ai_retry_count,
    )
