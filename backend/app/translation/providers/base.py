"""Provider abstraction for the Translation Engine (instruction.md section 8.2).

The engine never talks to an LLM vendor directly: it depends only on
TranslationModelProvider. Composite model ids are ALWAYS "<provider_id>/<model>".
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.schemas.translation import ModelInfo

COMPOSITE_SEP = "/"


@dataclass
class ProviderCompletion:
    """One provider completion: result text plus THIS call's token usage."""

    text: str
    usage: dict[str, int]


class ProviderError(Exception):
    """Raised when a translation provider fails; carries a user-safe message."""

    def __init__(self, message: str, user_message: str | None = None) -> None:
        super().__init__(message)
        self.user_message = user_message or message


def split_model_id(model_id: str) -> tuple[str, str]:
    """Split a composite "<provider_id>/<model>" id.

    The model part may itself contain slashes (e.g. "org/model" on OpenRouter),
    so only the FIRST separator splits provider from model.

    Raises ValueError when the id has no provider part.
    """
    if COMPOSITE_SEP not in model_id:
        raise ValueError(
            f"Invalid model id {model_id!r}: expected composite '<provider_id>/<model>'"
        )
    provider_id, model = model_id.split(COMPOSITE_SEP, 1)
    if not provider_id or not model:
        raise ValueError(f"Invalid model id {model_id!r}: empty provider or model part")
    return provider_id, model


class TranslationModelProvider(ABC):
    """One translation LLM provider (e.g. an OpenAI-compatible endpoint).

    Network-touching methods are async so routes can await them in the event
    loop; estimate_cost is a pure price lookup and stays sync.
    """

    #: Short identifier used as the prefix of composite model ids.
    provider_id: str = ""

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        """All models this provider offers (cached by implementations)."""

    @abstractmethod
    async def get_model_info(self, model_id: str) -> ModelInfo | None:
        """Info for a composite model id, or None when unknown."""

    @abstractmethod
    async def check_availability(self, model_id: str) -> bool:
        """True when the provider is configured and serves this model."""

    @abstractmethod
    async def translate(
        self,
        text: str,
        target_language: str,
        model_id: str,
        context: str = "",
    ) -> ProviderCompletion:
        """Translate `text` into `target_language`.

        `context` carries engine-provided guidance (glossary, stricter retry
        instructions) that implementations embed into the system prompt.
        Returns the translated text together with this call's token usage.
        Raises ProviderError on failure.
        """

    @abstractmethod
    def estimate_cost(
        self, input_tokens: int, output_tokens: int, model_id: str
    ) -> float | None:
        """Cost in USD, or None when prices are unknown. Never invents numbers."""

    async def aclose(self) -> None:
        """Release cached HTTP clients at process shutdown (default: nothing cached)."""
