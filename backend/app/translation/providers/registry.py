"""Provider registry built from TRANSLATION_PROVIDER_<ID>_* env config.

get_registry() returns a process-wide singleton; the engine and routes resolve
"<provider_id>/<model>" ids through it. Model catalogues are cached ~60s
in-process so listing models does not hammer GET /models.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from app.core.config import get_settings
from app.schemas.translation import ModelInfo, ProviderInfo, ProvidersResponse
from app.translation.providers.base import (
    TranslationModelProvider,
    split_model_id,
)
from app.translation.providers.openai_compatible import OpenAICompatibleProvider

logger = logging.getLogger(__name__)

_MODEL_CACHE_TTL = 60.0  # seconds


class ProviderRegistry:
    """Holds one provider instance per configured provider id."""

    def __init__(self, configs: list[Any] | None = None) -> None:
        if configs is None:
            configs = get_settings().translation_provider_configs()
        self._providers: dict[str, TranslationModelProvider] = {}
        for config in configs:
            self._providers[config.id] = OpenAICompatibleProvider(config)
        self._models_cache: dict[str, tuple[float, list[ModelInfo]]] = {}

    def list_provider_ids(self) -> list[str]:
        return list(self._providers)

    def get_provider(self, provider_id: str) -> TranslationModelProvider | None:
        """Provider by id, or None when not configured."""
        return self._providers.get(provider_id)

    def resolve_model_id(self, model_id: str) -> tuple[TranslationModelProvider | None, str]:
        """Split a composite id into (provider, model).

        Returns provider=None when the provider is not configured. Raises
        ValueError for a malformed (non-composite) id.
        """
        provider_id, model = split_model_id(model_id)
        return self._providers.get(provider_id), model

    async def _provider_models(self, provider: TranslationModelProvider) -> list[ModelInfo]:
        cached = self._models_cache.get(provider.provider_id)
        now = time.monotonic()
        if cached and now - cached[0] < _MODEL_CACHE_TTL:
            return cached[1]
        try:
            models = await provider.list_models()
        except Exception:
            logger.exception("Provider %s failed to list models", provider.provider_id)
            models = []
        self._models_cache[provider.provider_id] = (now, models)
        return models

    async def list_providers(self) -> ProvidersResponse:
        items: list[ProviderInfo] = []
        for provider_id, provider in self._providers.items():
            models = await self._provider_models(provider)
            configured = bool(getattr(provider.config, "is_configured", False))
            items.append(
                ProviderInfo(
                    id=provider_id,
                    name=provider.config.name,
                    available=configured,
                    models_count=len(models),
                    message=None if configured else "API key or base URL not configured",
                )
            )
        return ProvidersResponse(providers=items)

    async def list_models(self, provider_id: str | None = None) -> list[ModelInfo]:
        """Models across all providers, or of one provider. Empty list when
        no providers are configured."""
        models: list[ModelInfo] = []
        for pid, provider in self._providers.items():
            if provider_id is not None and pid != provider_id:
                continue
            models.extend(await self._provider_models(provider))
        return models

    async def get_model_info(self, model_id: str) -> ModelInfo | None:
        provider, _ = self.resolve_model_id(model_id)
        if provider is None:
            return None
        for info in await self._provider_models(provider):
            if info.model_id == model_id:
                return info
        return None

    async def aclose(self) -> None:
        """Close every provider's cached HTTP clients (process shutdown)."""
        for provider in self._providers.values():
            await provider.aclose()


_registry: ProviderRegistry | None = None


def get_registry() -> ProviderRegistry:
    global _registry
    if _registry is None:
        _registry = ProviderRegistry()
    return _registry


def reset_registry() -> None:
    """Test helper: drop the cached singleton so config changes take effect."""
    global _registry
    _registry = None
