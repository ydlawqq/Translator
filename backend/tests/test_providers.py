"""Provider layer: model catalogue parsing, pricing, translate prompt, errors."""
from __future__ import annotations

import json
from typing import Any

import pytest

from app.core.config import Settings, TranslationProviderConfig
from app.llm.openai_compat import LLMConnectionError, LLMResponseError
from app.schemas.translation import ModelInfo
from app.translation.providers.base import (
    ProviderCompletion,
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


def _ok_response() -> Any:
    from app.llm.openai_compat import LLMResponse

    return LLMResponse(content="translated text", usage={"prompt_tokens": 11, "completion_tokens": 7})


class _ScriptedClient:
    """Fake client whose chat() plays a scripted outcome list (exceptions first)."""

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.attempts = 0

    async def chat(self, messages: list[dict], tools=None, temperature: float = 0.2, max_tokens=None, extra=None) -> Any:
        self.attempts += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _retry_provider(
    monkeypatch: pytest.MonkeyPatch, outcomes: list[Any]
) -> tuple[OpenAICompatibleProvider, _ScriptedClient, list[float]]:
    """Provider with a scripted client and a recording fake sleep (never real)."""
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    prov = OpenAICompatibleProvider(_config(), sleep=fake_sleep)
    fake = _ScriptedClient(outcomes)
    monkeypatch.setattr(prov, "_client", lambda model: fake)
    return prov, fake, sleeps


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
        assert result.text == "translated text"
        call = fake.chat_calls[0]
        assert call["temperature"] == 0.2
        sent_system = call["messages"][0]["content"]
        sent_user = call["messages"][1]["content"]
        assert sent_system == system
        assert sent_user == "hello"
        assert fake.chat_calls[0]["messages"][1]["content"] != sent_system

    async def test_translate_returns_text_and_usage(self, provider) -> None:
        prov, _ = provider
        completion = await prov.translate("x", "Russian", "testprov/m-lite")
        assert completion.text == "translated text"
        assert completion.usage == {"prompt_tokens": 11, "completion_tokens": 7}

    async def test_unconfigured_raises(self) -> None:
        prov = OpenAICompatibleProvider(_config(api_key="", base_url=""))
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "not configured" in excinfo.value.user_message.lower()

    async def test_connection_error_retried_then_mapped(self, monkeypatch) -> None:
        prov, fake, sleeps = _retry_provider(
            monkeypatch, [LLMConnectionError("network down")] * 3
        )
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "reach" in excinfo.value.user_message.lower()
        assert fake.attempts == 3
        assert sleeps == [1.0, 2.0]

    async def test_http_error_retried_then_mapped(self, monkeypatch) -> None:
        prov, fake, sleeps = _retry_provider(monkeypatch, [LLMResponseError("503 from upstream", 503)] * 3)
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "503" in excinfo.value.user_message
        assert fake.attempts == 3
        assert sleeps == [1.0, 2.0]

    async def test_empty_completion_raises(self, monkeypatch) -> None:
        from app.llm.openai_compat import LLMResponse

        prov = OpenAICompatibleProvider(_config())

        class EmptyClient:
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

    async def test_aclose_closes_every_provider(self, monkeypatch) -> None:
        registry = ProviderRegistry([_config(), _config(id="other", name="Other")])
        closed: list[str] = []

        async def spy_aclose(self: OpenAICompatibleProvider) -> None:
            closed.append(self.provider_id)

        monkeypatch.setattr(OpenAICompatibleProvider, "aclose", spy_aclose)
        await registry.aclose()
        assert sorted(closed) == ["other", "testprov"]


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
                return ProviderCompletion(text=text, usage={})

            def estimate_cost(self, input_tokens, output_tokens, model_id):
                return None

        minimal = Minimal()
        assert isinstance(ModelInfo, type)  # schema import sanity
        reset_registry()  # no-op safety for global state


class TestCompletionRetries:
    async def test_429_then_success(self, monkeypatch) -> None:
        prov, fake, sleeps = _retry_provider(
            monkeypatch, [LLMResponseError("429: quota", 429), _ok_response()]
        )
        completion = await prov.translate("x", "ru", "testprov/m-lite")
        assert completion.text == "translated text"
        assert fake.attempts == 2
        assert sleeps == [1.0]

    async def test_500_then_success(self, monkeypatch) -> None:
        prov, fake, sleeps = _retry_provider(
            monkeypatch, [LLMResponseError("500: upstream", 500), _ok_response()]
        )
        completion = await prov.translate("x", "ru", "testprov/m-lite")
        assert completion.text == "translated text"
        assert fake.attempts == 2
        assert sleeps == [1.0]

    async def test_400_not_retried(self, monkeypatch) -> None:
        prov, fake, sleeps = _retry_provider(monkeypatch, [LLMResponseError("400 bad request", 400)])
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "400" in excinfo.value.user_message
        assert fake.attempts == 1
        assert sleeps == []

    async def test_connection_errors_then_success(self, monkeypatch) -> None:
        prov, fake, sleeps = _retry_provider(
            monkeypatch, [LLMConnectionError("boom"), LLMConnectionError("boom"), _ok_response()]
        )
        completion = await prov.translate("x", "ru", "testprov/m-lite")
        assert completion.text == "translated text"
        assert fake.attempts == 3
        assert sleeps == [1.0, 2.0]

    async def test_three_429s_exhaust_retries(self, monkeypatch) -> None:
        prov, fake, sleeps = _retry_provider(
            monkeypatch, [LLMResponseError("429: quota", 429)] * 3
        )
        with pytest.raises(ProviderError) as excinfo:
            await prov.translate("x", "ru", "testprov/m-lite")
        assert "429" in excinfo.value.user_message
        assert fake.attempts == 3
        assert sleeps == [1.0, 2.0]

    async def test_429_honors_retry_after_header(self, monkeypatch) -> None:
        import httpx

        from app.llm.openai_compat import LLMConfig, OpenAICompatibleClient

        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        prov = OpenAICompatibleProvider(_config(), sleep=fake_sleep)
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(429, headers={"Retry-After": "7"}, text="rate limited")
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "translated text"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 7},
                },
            )

        def make_client(model: str) -> OpenAICompatibleClient:
            # bypasses the provider's client cache: each call builds a real client on MockTransport
            client = OpenAICompatibleClient(
                LLMConfig(api_key="k", base_url="https://api.test/v1", model="m-lite")
            )
            client._client = httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="https://api.test/v1"
            )
            return client

        monkeypatch.setattr(prov, "_client", make_client)
        completion = await prov.translate("x", "ru", "testprov/m-lite")
        assert completion.text == "translated text"
        assert completion.usage == {"prompt_tokens": 11, "completion_tokens": 7}
        assert len(requests) == 2
        assert sleeps == [7.0]


class TestClientReuse:
    async def test_one_client_per_model_reused_and_closed(self, monkeypatch) -> None:
        built: list[str] = []
        closed: list[str] = []

        class SpyClient:
            def __init__(self, config: Any) -> None:
                built.append(config.model)
                self.config = config

            async def chat(self, messages, tools=None, temperature=0.2, max_tokens=None, extra=None):
                return _ok_response()

            async def aclose(self) -> None:
                closed.append(self.config.model)

        monkeypatch.setattr(
            "app.translation.providers.openai_compatible.OpenAICompatibleClient", SpyClient
        )
        prov = OpenAICompatibleProvider(_config())
        await prov.translate("x", "ru", "testprov/m-lite")
        await prov.translate("y", "ru", "testprov/m-lite")
        await prov.translate("z", "ru", "testprov/m-pro")

        assert built == ["m-lite", "m-pro"], "one client per model, reused across calls"
        assert closed == [], "callers must not close the shared client"
        await prov.aclose()
        assert sorted(closed) == ["m-lite", "m-pro"]
