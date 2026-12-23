from __future__ import annotations

from app.ai.base import AIProvider


class UnknownAIProvider(LookupError):
    pass


class AIProviderRegistry:
    def __init__(self, providers: list[AIProvider] | None = None):
        self._providers: dict[str, AIProvider] = {}
        for provider in providers or []:
            self.register(provider)

    def register(self, provider: AIProvider) -> None:
        name = provider.name.strip().upper()
        if not name:
            raise ValueError("AI_PROVIDER_NAME_INVALID")
        if name in self._providers:
            raise ValueError("AI_PROVIDER_ALREADY_REGISTERED")
        self._providers[name] = provider

    def get(self, name: str) -> AIProvider:
        try:
            return self._providers[name.strip().upper()]
        except KeyError as exc:
            raise UnknownAIProvider("AI_PROVIDER_UNKNOWN") from exc

    def contains(self, name: str) -> bool:
        return name.strip().upper() in self._providers
