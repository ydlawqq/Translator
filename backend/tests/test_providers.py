"""Provider layer: model catalogue parsing, pricing, translate prompt, errors."""
from __future__ import annotations

import json
from typing import Any

import pytest

from app.core.config import Settings, TranslationProviderConfig
from app.llm.openai_compat import LLMConnectionError, LLMResponseError
from app.schemas.translation import ModelInfo
from app.translation.providers.base import (
    ProviderError,
    TranslationModelProvider,
    split_model_id,
)
from app.translation.providers.openai_compatible import (
    OpenAICompatibleProvider,
    build_glossary_prompt,
    build_translation_system_prompt,
    parse_glossary_json,
)
from app.translation.providers.registry import ProviderRegistry, reset_registry


def _config(**overrides: Any) -> TranslationProviderConfig:
    values: dict[str, Any] = {
        "id": "testprov",
        "name": "Test Provider",
        "api_key": "sk-test-key",
        "base_url": "https://api.test/v1",
        "models": ["m-lite", "m-pro"],
        "prices": {"m-lite": (0.1, 0.3), "m-pro": (None, 0.9)},
    }
    values.update(overrides)
    return TranslationProviderConfig(**values)


class _FakeClient:
    """Stands in for OpenAICompatibleClient; captures chat payloads."""

    def __init__(self, provider: OpenAICompatibleProvider, models_payload: list[dict] | None, fail_models: bool = False) -> None:
        self.provider = provider
        self.models_payload = models_payload
        self.fail_models = fail_models
        self.chat_calls: list[dict] = []

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def list_models(self) -> list[dict]:
        if self.fail_models:
            raise LLMConnectionError("boom")
        return self.models_payload or []

    async def chat(self, messages: list[dict], tools=None, temperature: float = 0.2, max_tokens=None, extra=None) -> Any:
        from app.llm.openai_compat import LLMResponse

        self.chat_calls.append({"messages": messages, "temperature": temperature, "extra": extra})
        return LLMResponse(content="translated text", usage={"prompt_tokens": 11, "completion_tokens": 7})


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> tuple[OpenAICompatibleProvider, _FakeClient]:
    prov = OpenAICompatibleProvider(_config())
    fake = _FakeClient(prov, models_payload=[
        {"id": "m-lite", "context_length": 128000},
        {"id": "m-pro"},
        {"id": "m-dynamic", "context_window": 8192},
    ])
    monkeypatch.setattr(prov, "_client", lambda model: fake)
    return prov, fake


class TestSplitModelId:
    def test_basic(self) -> None:
        assert split_model_id("openai/gpt-4o") == ("openai", "gpt-4o")

    def test_model_with_slash(self) -> None:
        assert split_model_id("openrouter/org/model") == ("openrouter", "org/model")

    def test_invalid(self) -> None:
        with pytest.raises(ValueError):
            split_model_id("no-slash")


class TestCatalogue:
    async def test_union_explicit_and_dynamic(self, provider) -> None:
        prov, _ = provider
        models = await prov.list_models()
        ids = [m.model_id for m in models]
        assert ids == ["testprov/m-lite", "testprov/m-pro", "testprov/m-dynamic"]

    async def test_context_window_from_payload(self, provider) -> None:
        prov, _ = provider
        by_id = {m.model_id: m for m in await prov.list_models()}
        assert by_id["testprov/m-lite"].context_window == 128000
        assert by_id["testprov/m-pro"].context_window is None
        assert by_id["testprov/m-dynamic"].context_window == 8192

    async def test_pricing_from_config(self, provider) -> None:
        prov, _ = provider
        by_id = {m.model_id: m for m in await prov.list_models()}
        assert by_id["testprov/m-lite"].pricing.input_per_1m == 0.1
        assert by_id["testprov/m-lite"].pricing.output_per_1m == 0.3
        assert by_id["testprov/m-pro"].pricing is None  # input price missing

    async def test_available_requires_key(self, provider) -> None:
        prov, _ = provider
        models = await prov.list_models()
        assert all(m.available for m in models)

        unconfigured = OpenAICompatibleProvider(_config(api_key="", base_url=""))
        unconfigured_models = await unconfigured.list_models()
        assert [m.model_id for m in unconfigured_models] == [
            "testprov/m-lite", "testprov/m-pro"
        ]
        assert all(not m.available for m in unconfigured_models)

    async def test_dynamic_fetch_failure_falls_back_to_explicit(self, monkeypatch) -> None:
        prov = OpenAICompatibleProvider(_config())
        fake = _FakeClient(prov, models_payload=None, fail_models=True)
        monkeypatch.setattr(prov, "_client", lambda model: fake)
        models = await prov.list_models()
        assert [m.model_id for m in models] == ["testprov/m-lite", "testprov/m-pro"]

    async def test_no_models_at_all(self, monkeypatch) -> None:
        prov = OpenAICompatibleProvider(_config(models=[], prices={}))
        fake = _FakeClient(prov, models_payload=None, fail_models=True)
        monkeypatch.setattr(prov, "_client", lambda model: fake)
        assert await prov.list_models() == []

    async def test_models_cache_hit(self, provider) -> None:
        prov, fake = provider
        await prov.list_models()
        fake.models_payload = [{"id": "changed"}]
        again = await prov.list_models()
        assert again[0].model_id == "testprov/m-lite", "cache must shield /models for 60s"

    async def test_get_model_info_and_availability(self, provider) -> None:
        prov, _ = provider
        info = await prov.get_model_info("testprov/m-lite")
        assert info is not None and info.display_name == "m-lite"
        assert await prov.get_model_info("other/m-lite") is None
        assert await prov.get_model_info("testprov/unknown") is None
        assert await prov.check_availability("testprov/m-lite") is True
        assert await prov.check_availability("testprov/unknown") is False
        assert await prov.check_availability("other/m-lite") is False


class TestTranslate:
    async def test_prompt_and_temperature(self, provider) -> None:
        prov, fake = provider
        system = build_translation_system_prompt("Russian", "GLOSSARY-CONTEXT")
        assert "Russian" in system
        assert "⟦" in system and "placeholder" in system.lower()
        assert "GLOSSARY-CONTEXT" in system

        result = await prov.translate("hello", "Russian", "testprov/m-lite", "GLOSSARY-CONTEXT")
        assert result == "translated text"
        call = fake.chat_calls[0]
        assert call["temperature"] == 0.2
        sent_system = call["messages"][0]["content"]
        sent_user = call["messages"][1]["content"]
        assert sent_system == system
        assert sent_user == "hello"
        assert fake.chat_calls[0]["messages"][1]["content"] != sent_system

    async def test_usage_recorded(self, provider) -> None:
        prov, _ = provider
        await prov.translate("x", "Russian", "testprov/m-lite")
        assert prov.consume_usage() == {"prompt_tokens": 11, "completion_tokens": 7}
        assert prov.consume_usage() == {}  # reset after read

    async def test_unconfigured_raises(self) -> None:
        prov = OpenAICompatibleProvider(_config(api_key="", base_url=""))
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "not configured" in excinfo.value.user_message.lower()

    async def test_connection_error_mapped(self, monkeypatch) -> None:
        prov = OpenAICompatibleProvider(_config())

        class FailClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return None

            async def chat(self, *a, **kw):
                raise LLMConnectionError("network down")

        monkeypatch.setattr(prov, "_client", lambda model: FailClient())
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "reach" in excinfo.value.user_message.lower()

    async def test_http_error_mapped(self, monkeypatch) -> None:
        prov = OpenAICompatibleProvider(_config())

        class FailClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return None

            async def chat(self, *a, **kw):
                raise LLMResponseError("503 from upstream", 503)

        monkeypatch.setattr(prov, "_client", lambda model: FailClient())
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "503" in excinfo.value.user_message

    async def test_empty_completion_raises(self, monkeypatch) -> None:
        from app.llm.openai_compat import LLMResponse

        prov = OpenAICompatibleProvider(_config())

        class EmptyClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return None

            async def chat(self, *a, **kw):
                return LLMResponse(content="   ", usage={})

        monkeypatch.setattr(prov, "_client", lambda model: EmptyClient())
        with pytest.raises(ProviderError):
            await prov.translate("x", "ru", "testprov/m-lite")


class TestExtraBody:
    def _configure(
        self, monkeypatch: pytest.MonkeyPatch, extra_body: str | None
    ) -> TranslationProviderConfig:
        monkeypatch.setenv("TRANSLATION_PROVIDER_TESTPROV_API_KEY", "sk-x")
        monkeypatch.setenv("TRANSLATION_PROVIDER_TESTPROV_BASE_URL", "https://api.test/v1")
        if extra_body is None:
            monkeypatch.delenv("TRANSLATION_PROVIDER_TESTPROV_EXTRA_BODY", raising=False)
        else:
            monkeypatch.setenv("TRANSLATION_PROVIDER_TESTPROV_EXTRA_BODY", extra_body)
        settings = Settings(translation_providers="testprov")
        (config,) = settings.translation_provider_configs()
        return config

    def test_valid_object_parsed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        config = self._configure(monkeypatch, '{"thinking": {"type": "disabled"}}')
        assert config.extra_body == {"thinking": {"type": "disabled"}}

    def test_absent_and_empty_default_to_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert self._configure(monkeypatch, None).extra_body == {}
        assert self._configure(monkeypatch, "").extra_body == {}
        assert self._configure(monkeypatch, "   ").extra_body == {}

    def test_malformed_json_raises_with_env_var_and_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with pytest.raises(
            ValueError, match="TRANSLATION_PROVIDER_TESTPROV_EXTRA_BODY"
        ) as excinfo:
            self._configure(monkeypatch, '{"thinking": ')
        assert "'{\"thinking\": '" in str(excinfo.value)

    def test_non_object_json_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with pytest.raises(ValueError, match="must be a JSON object"):
            self._configure(monkeypatch, '["not", "an", "object"]')

    async def test_translate_request_carries_extra_body(self, monkeypatch: pytest.MonkeyPatch) -> None:
        prov = OpenAICompatibleProvider(_config(extra_body={"thinking": {"type": "disabled"}}))
        fake = _FakeClient(prov, models_payload=[])
        monkeypatch.setattr(prov, "_client", lambda model: fake)
        await prov.translate("hello", "Russian", "testprov/m-lite")
        assert fake.chat_calls[0]["extra"] == {"thinking": {"type": "disabled"}}

    async def test_glossary_request_carries_extra_body(self, monkeypatch: pytest.MonkeyPatch) -> None:
        prov = OpenAICompatibleProvider(_config(extra_body={"thinking": {"type": "disabled"}}))
        fake = _FakeClient(prov, models_payload=[])
        monkeypatch.setattr(prov, "_client", lambda model: fake)
        await prov.complete("system", "excerpt", "testprov/m-lite")
        assert fake.chat_calls[0]["extra"] == {"thinking": {"type": "disabled"}}

    async def test_empty_extra_body_sends_none(self, provider) -> None:
        prov, fake = provider
        await prov.translate("x", "Russian", "testprov/m-lite")
        assert fake.chat_calls[0]["extra"] is None


class TestEstimateCost:
    def test_known_prices(self, provider) -> None:
        prov, _ = provider
        assert prov.estimate_cost(1_000_000, 1_000_000, "testprov/m-lite") == pytest.approx(0.4)
        assert prov.estimate_cost(500_000, 0, "testprov/m-lite") == pytest.approx(0.05)

    def test_never_invents_prices(self, provider) -> None:
        prov, _ = provider
        assert prov.estimate_cost(1000, 1000, "testprov/m-pro") is None  # half-configured
        assert prov.estimate_cost(1000, 1000, "testprov/unknown") is None


class TestGlossaryParsing:
    def test_valid_json(self) -> None:
        raw = '{"transformer": "трансформер", " loss ": " потеря "}'
        assert parse_glossary_json(raw) == {"transformer": "трансформер", "loss": "потеря"}

    def test_code_fenced(self) -> None:
        raw = "```json\n{\"a\": \"b\"}\n```"
        assert parse_glossary_json(raw) == {"a": "b"}

    def test_invalid(self) -> None:
        with pytest.raises(ValueError):
            parse_glossary_json("not json")
        with pytest.raises(ValueError):
            parse_glossary_json(json.dumps(["list", "not", "dict"]))
        with pytest.raises(ValueError):
            parse_glossary_json(json.dumps({"k": 123}))

    def test_glossary_prompt_shape(self) -> None:
        system, user = build_glossary_prompt("EXCERPT", "German")
        assert "STRICT JSON" in system
        assert "German" in system and "German" in user
        assert "EXCERPT" in user


class TestRegistry:
    async def test_registry_from_configs(self) -> None:
        registry = ProviderRegistry([_config()])
        providers = await registry.list_providers()
        assert providers.providers[0].id == "testprov"
        assert providers.providers[0].available is True
        assert providers.providers[0].models_count == 2  # explicit list; /models unreachable

        models = await registry.list_models()
        assert {m.model_id for m in models} == {"testprov/m-lite", "testprov/m-pro"}

        resolved_provider, model = registry.resolve_model_id("testprov/m-lite")
        assert model == "m-lite" and resolved_provider is not None

    async def test_unconfigured_provider_listed_unavailable(self) -> None:
        registry = ProviderRegistry([_config(api_key="", base_url="")])
        providers = await registry.list_providers()
        assert providers.providers[0].available is False
        assert providers.providers[0].message is not None

    def test_unknown_provider_resolves_none(self) -> None:
        registry = ProviderRegistry([])
        provider, model = registry.resolve_model_id("ghost/m")
        assert provider is None and model == "m"

    def test_empty_registry_lists_nothing(self) -> None:
        registry = ProviderRegistry([])
        assert registry.list_provider_ids() == []


class TestAbcContract:
    def test_base_defaults(self) -> None:
        class Minimal(TranslationModelProvider):
            provider_id = "m"

            async def list_models(self):
                return []

            async def get_model_info(self, model_id):
                return None

            async def check_availability(self, model_id):
                return False

            async def translate(self, text, target_language, model_id, context=""):
                return text

            def estimate_cost(self, input_tokens, output_tokens, model_id):
                return None

        minimal = Minimal()
        assert minimal.consume_usage() == {}
        assert isinstance(ModelInfo, type)  # schema import sanity
        reset_registry()  # no-op safety for global state
