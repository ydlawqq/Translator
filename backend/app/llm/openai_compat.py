"""Universal OpenAI-compatible async LLM client.

This is the low-level HTTP layer shared by BOTH AI circuits:
- Research Agent uses it with its own config (RESEARCH_LLM_*)
- Translation Engine uses it through provider configs (TRANSLATION_PROVIDER_*)

Each circuit instantiates its own client; no shared state. New providers with
OpenAI-compatible endpoints work without code changes.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Base error for LLM calls."""


class LLMConnectionError(LLMError):
    pass


class LLMResponseError(LLMError):
    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after  # numeric Retry-After seconds from a 429; None if absent/unparseable


class LLMNotConfiguredError(LLMError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict[str, int] = field(default_factory=dict)  # prompt_tokens, completion_tokens


@dataclass
class LLMConfig:
    api_key: str
    base_url: str
    model: str
    timeout: float = 180.0

    def validate(self) -> None:
        if not self.api_key or not self.base_url or not self.model:
            raise LLMNotConfiguredError(
                "LLM is not configured: api_key, base_url and model are required"
            )


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    """Numeric Retry-After header in seconds, or None (date form unsupported)."""
    raw = resp.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(raw.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


HTTP_POOL_LIMITS = httpx.Limits(max_connections=32, max_keepalive_connections=16)


class OpenAICompatibleClient:
    """Thin async client for chat completions (with tools, with streaming) and /models."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config
        self._client = httpx.AsyncClient(
            base_url=config.base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {config.api_key}"},
            timeout=httpx.Timeout(config.timeout, connect=15.0),
            limits=HTTP_POOL_LIMITS,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "OpenAICompatibleClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def list_models(self) -> list[dict[str, Any]]:
        try:
            resp = await self._client.get("/models")
        except httpx.HTTPError as exc:
            raise LLMConnectionError(f"Failed to reach provider: {exc}") from exc
        if resp.status_code >= 400:
            raise LLMResponseError(
                f"Provider returned {resp.status_code} for /models", resp.status_code
            )
        data = resp.json()
        return data.get("data", [])

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if extra:
            payload.update(extra)
        try:
            resp = await self._client.post("/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise LLMConnectionError(f"Failed to reach provider: {exc}") from exc
        if resp.status_code >= 400:
            detail = resp.text[:500]
            raise LLMResponseError(
                f"Provider returned {resp.status_code}: {detail}",
                resp.status_code,
                _retry_after_seconds(resp) if resp.status_code == 429 else None,
            )
        return self._parse_completion(resp.json())

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield stream events: {"type": "delta"|"reasoning", "content": str} | {"type": "tool_calls", ...} | {"type": "done", ...}"""
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if extra:
            payload.update(extra)

        accumulated_content: list[str] = []
        tool_calls_acc: dict[int, dict[str, str]] = {}
        usage: dict[str, int] = {}
        finish_reason = ""
        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", "replace")[:500]
                    raise LLMResponseError(
                        f"Provider returned {resp.status_code}: {body}", resp.status_code
                    )
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    usage.update(event.get("usage") or {})
                    for choice in event.get("choices", []):
                        delta = choice.get("delta") or {}
                        if delta.get("reasoning"):
                            yield {"type": "reasoning", "content": delta["reasoning"]}
                        if delta.get("content"):
                            accumulated_content.append(delta["content"])
                            yield {"type": "delta", "content": delta["content"]}
                        for tc in delta.get("tool_calls") or []:
                            idx = tc.get("index", 0)
                            acc = tool_calls_acc.setdefault(
                                idx, {"id": "", "name": "", "arguments": ""}
                            )
                            if tc.get("id"):
                                acc["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                acc["name"] += fn["name"]
                            if fn.get("arguments"):
                                acc["arguments"] += fn["arguments"]
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
        except httpx.HTTPError as exc:
            raise LLMConnectionError(f"Stream failed: {exc}") from exc

        if tool_calls_acc:
            calls = [
                ToolCall(id=tc["id"], name=tc["name"], arguments=tc["arguments"])
                for _, tc in sorted(tool_calls_acc.items())
            ]
            yield {"type": "tool_calls", "tool_calls": calls}
        yield {"type": "done", "finish_reason": finish_reason, "usage": usage}

    @staticmethod
    def _parse_completion(data: dict[str, Any]) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            raise LLMResponseError("Provider returned no choices")
        message = choices[0].get("message") or {}
        tool_calls = [
            ToolCall(
                id=tc.get("id", ""),
                name=(tc.get("function") or {}).get("name", ""),
                arguments=(tc.get("function") or {}).get("arguments", "{}"),
            )
            for tc in message.get("tool_calls") or []
        ]
        usage = data.get("usage") or {}
        return LLMResponse(
            content=message.get("content") or "",
            tool_calls=tool_calls,
            finish_reason=choices[0].get("finish_reason", ""),
            usage={
                "prompt_tokens": usage.get("prompt_tokens", 0) or 0,
                "completion_tokens": usage.get("completion_tokens", 0) or 0,
            },
        )
