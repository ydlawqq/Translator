# noqa: SIZE_OK — one provider: prompts, model catalogue, retrying completion,
# pricing and glossary parsing all hang off one config object; splitting them
# would scatter provider-internal helpers (_strip_code_fences) across modules.
"""OpenAI-compatible translation provider.

Works with any endpoint exposing /chat/completions and /models (OpenAI,
OpenRouter, vLLM, LiteLLM, ...). Config comes from
app.core.config.TranslationProviderConfig (TRANSLATION_PROVIDER_<ID>_* env vars).

One low-level OpenAICompatibleClient per model, created lazily and reused
across calls (TCP+TLS handshake once); no shared state with the Research
Agent circuit (instruction.md section 4.3).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import NoReturn

from app.core.config import TranslationProviderConfig, get_settings
from app.llm.openai_compat import (
    LLMConnectionError,
    LLMError,
    LLMNotConfiguredError,
    LLMResponseError,
    OpenAICompatibleClient,
)
from app.schemas.translation import ModelInfo, PricingInfo
from app.translation.providers.base import (
    COMPOSITE_SEP,
    ProviderCompletion,
    ProviderError,
    TranslationModelProvider,
    split_model_id,
)

logger = logging.getLogger(__name__)

_MODEL_CACHE_TTL = 60.0  # seconds, in-process; avoids hammering GET /models

# Transient-failure retry schedule: 3 attempts total, 429/5xx/connection only.
RETRY_BACKOFF_SECONDS = (1.0, 2.0)
MAX_COMPLETION_ATTEMPTS = 1 + len(RETRY_BACKOFF_SECONDS)
RETRY_AFTER_CAP_SECONDS = 30.0

# Keys some OpenAI-compatible servers use for the context window in /models payloads.
_CONTEXT_KEYS = ("context_length", "context_window", "max_context_length", "max_model_len")


def build_translation_system_prompt(target_language: str, context: str = "") -> str:
    """System prompt for block translation. `context` may carry a glossary or
    stricter retry instructions supplied by the engine."""
    prompt = (
        f"You are a professional translator of scientific research papers. "
        f"Translate the user's text into {target_language}.\n"
        "Rules:\n"
        "- Translate all prose faithfully; do not add, remove or summarize content.\n"
        "- Preserve every LaTeX command, environment and brace structure exactly "
        "(for example \\section{...}, \\item, \\textbf{...}, \\caption{...}).\n"
        "- Keep every placeholder token of the form \u27e6...\u27e7 exactly as it is: "
        "never translate, rename, merge, move or drop placeholder tokens.\n"
        "- Do not translate math, URLs, DOIs, emails, citation keys, variable names "
        "or bibliographic identifiers.\n"
        "- Preserve proper nouns of papers, journals and people.\n"
        "- Keep scientific terminology consistent; if a glossary is provided, follow it.\n"
        "- Return ONLY the translated text: no commentary, no notes, no code fences."
    )
    if context:
        prompt += "\n\n" + context
    return prompt


def build_glossary_prompt(excerpt: str, target_language: str) -> tuple[str, str]:
    """(system, user) prompts for the one-shot glossary extraction call."""
    system = (
        "You extract terminology for scientific translators. "
        "Reply with STRICT JSON only: an object mapping source term to "
        f"{target_language} translation. No commentary, no code fences."
    )
    user = (
        f"Extract 5 to 15 key domain terms from the following excerpt of a research "
        f"paper and give their {target_language} translations.\n\n"
        f"Excerpt:\n{excerpt}"
    )
    return system, user


def _strip_code_fences(text: str) -> str:
    """Remove a wrapping markdown code fence if the model added one anyway."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        body = "\n".join(lines[1:-1])
        # Drop a possible language tag on the first fence line.
        body = re.sub(r"^```[\w+-]*\s*\n?", "", body + "\n", count=1)
        return body
    return text


def _short_name(model_id: str) -> str:
    return model_id.split(COMPOSITE_SEP)[-1]


class OpenAICompatibleProvider(TranslationModelProvider):
    """Provider for any OpenAI-compatible endpoint, driven purely by config."""

    def __init__(
        self,
        config: TranslationProviderConfig,
        *,
        timeout: float | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.config = config
        self.provider_id = config.id
        self._timeout = timeout if timeout is not None else get_settings().llm_timeout
        self._sleep = sleep
        self._models_cache: list[ModelInfo] | None = None
        self._models_cached_at: float = 0.0
        self._clients: dict[str, OpenAICompatibleClient] = {}

    # -- client ---------------------------------------------------------

    def _client(self, model: str) -> OpenAICompatibleClient:
        from app.llm.openai_compat import LLMConfig

        client = self._clients.get(model)
        if client is None:
            client = OpenAICompatibleClient(
                LLMConfig(
                    api_key=self.config.api_key,
                    base_url=self.config.base_url,
                    model=model,
                    timeout=self._timeout,
                )
            )
            self._clients[model] = client
        return client

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()

    def _validate_config(self) -> None:
        if not self.config.is_configured:
            raise ProviderError(
                f"Provider '{self.provider_id}' is not configured",
                user_message=(
                    f"Provider '{self.provider_id}' is not configured "
                    "(missing API key or base URL)"
                ),
            )

    # -- model catalogue -------------------------------------------------

    async def list_models(self) -> list[ModelInfo]:
        """Union of explicit `models` config + dynamic GET /models.

        Dynamic listing failure falls back to the explicit list; when both are
        empty the provider has no models (treated as unavailable).
        """
        now = time.monotonic()
        if self._models_cache is not None and now - self._models_cached_at < _MODEL_CACHE_TTL:
            return self._models_cache

        dynamic: dict[str, dict] = {}
        dynamic_ids: list[str] = []
        if self.config.is_configured:
            try:
                entries = await self._client("").list_models()
                for entry in entries:
                    mid = str(entry.get("id") or "").strip()
                    if mid:
                        dynamic[mid] = entry
                        if mid not in dynamic_ids:
                            dynamic_ids.append(mid)
            except (LLMConnectionError, LLMResponseError) as exc:
                logger.warning("Provider %s: /models fetch failed: %s", self.provider_id, exc)

        ordered: list[str] = []
        for mid in self.config.models:
            if mid not in ordered:
                ordered.append(mid)
        for mid in dynamic_ids:
            if mid not in ordered:
                ordered.append(mid)

        models = [self._model_info(mid, dynamic.get(mid)) for mid in ordered]
        self._models_cache = models
        self._models_cached_at = now
        return models

    def _model_info(self, model: str, entry: dict | None) -> ModelInfo:
        context_window: int | None = None
        if entry:
            for key in _CONTEXT_KEYS:
                value = entry.get(key)
                if isinstance(value, int) and value > 0:
                    context_window = value
                    break
        pricing: PricingInfo | None = None
        prices = self.config.prices.get(model)
        if prices and prices[0] is not None and prices[1] is not None:
            pricing = PricingInfo(input_per_1m=prices[0], output_per_1m=prices[1])
        return ModelInfo(
            model_id=f"{self.provider_id}{COMPOSITE_SEP}{model}",
            provider_id=self.provider_id,
            display_name=_short_name(model),
            description=None,
            context_window=context_window,
            available=self.config.is_configured,
            pricing=pricing,
            message=None if self.config.is_configured else "API key or base URL not configured",
        )

    async def get_model_info(self, model_id: str) -> ModelInfo | None:
        provider_id, model = split_model_id(model_id)
        if provider_id != self.provider_id:
            return None
        for info in await self.list_models():
            if info.model_id == model_id:
                return info
        return None

    async def check_availability(self, model_id: str) -> bool:
        provider_id, model = split_model_id(model_id)
        if provider_id != self.provider_id or not self.config.is_configured:
            return False
        return any(info.model_id == model_id for info in await self.list_models())

    # -- translation ------------------------------------------------------

    async def translate(
        self,
        text: str,
        target_language: str,
        model_id: str,
        context: str = "",
    ) -> ProviderCompletion:
        _, model = split_model_id(model_id)
        self._validate_config()
        system = build_translation_system_prompt(target_language, context)
        return await self._complete(system, text, model)

    async def complete(self, system: str, user: str, model_id: str) -> ProviderCompletion:
        """Generic single completion (used by the engine for glossary extraction)."""
        _, model = split_model_id(model_id)
        self._validate_config()
        return await self._complete(system, user, model)

    def _transient_retry_delay(self, attempt: int, exc: LLMError) -> float | None:
        """Seconds to wait before retrying `exc` after `attempt` (1-based), or
        None when the error is not transient or attempts are exhausted."""
        if isinstance(exc, LLMResponseError):
            status = exc.status_code or 0
            if status != 429 and status < 500:
                return None
        if attempt > len(RETRY_BACKOFF_SECONDS):
            return None
        if isinstance(exc, LLMResponseError) and exc.retry_after is not None:
            return min(exc.retry_after, RETRY_AFTER_CAP_SECONDS)
        return RETRY_BACKOFF_SECONDS[attempt - 1]

    async def _complete(self, system: str, user: str, model: str) -> ProviderCompletion:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        client = self._client(model)
        for attempt in range(1, MAX_COMPLETION_ATTEMPTS + 1):
            try:
                response = await client.chat(
                    messages, temperature=0.2, extra=self.config.extra_body or None
                )
            except LLMNotConfiguredError as exc:
                raise ProviderError(str(exc), user_message="Translation provider is not configured") from exc
            except (LLMConnectionError, LLMResponseError) as exc:
                delay = self._transient_retry_delay(attempt, exc)
                if delay is None:
                    self._raise_mapped(exc)
                logger.warning(
                    "Provider %s: attempt %d failed (%s); retrying in %.1fs",
                    self.provider_id, attempt, exc, delay,
                )
                await self._sleep(delay)
                continue
            content = _strip_code_fences(response.content).strip()
            if not content:
                raise ProviderError(
                    "Provider returned an empty completion",
                    user_message="Translation provider returned an empty response",
                )
            return ProviderCompletion(text=content, usage=dict(response.usage))
        raise AssertionError("unreachable: last attempt always raises inside the loop")

    def _raise_mapped(self, exc: LLMError) -> NoReturn:
        """Map a non-retryable (or exhausted) LLM error to ProviderError."""
        if isinstance(exc, LLMConnectionError):
            logger.warning("Provider %s connection error: %s", self.provider_id, exc)
            raise ProviderError(
                str(exc), user_message="Could not reach the translation provider"
            ) from exc
        logger.warning("Provider %s response error: %s", self.provider_id, exc)
        raise ProviderError(
            str(exc), user_message=f"Translation provider returned an error ({exc.status_code})"
        ) from exc

    # -- pricing -----------------------------------------------------------

    def estimate_cost(
        self, input_tokens: int, output_tokens: int, model_id: str
    ) -> float | None:
        _, model = split_model_id(model_id)
        prices = self.config.prices.get(model)
        if not prices or prices[0] is None or prices[1] is None:
            return None  # never invent prices
        return input_tokens / 1e6 * prices[0] + output_tokens / 1e6 * prices[1]


def parse_glossary_json(raw: str) -> dict[str, str]:
    """Parse the glossary model output into a {source: translation} dict.

    Raises ValueError when the payload is not a plain JSON string->string map.
    """
    text = _strip_code_fences(raw).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Glossary output is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Glossary output is not a JSON object")
    glossary: dict[str, str] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError("Glossary output must map strings to strings")
        if key.strip() and value.strip():
            glossary[key.strip()] = value.strip()
    return glossary
