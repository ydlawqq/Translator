"""Translation model provider abstraction (instruction.md section 8.2)."""
from app.translation.providers.base import (
    ProviderError,
    TranslationModelProvider,
    split_model_id,
)
from app.translation.providers.openai_compatible import OpenAICompatibleProvider
from app.translation.providers.registry import ProviderRegistry, get_registry, reset_registry

__all__ = [
    "OpenAICompatibleProvider",
    "ProviderError",
    "ProviderRegistry",
    "TranslationModelProvider",
    "get_registry",
    "reset_registry",
    "split_model_id",
]
