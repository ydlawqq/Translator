"""Queue helpers share one lazily created Redis client; close_redis() resets it.

No real Redis: from_url is replaced with a factory returning fakes, and the
module pool is reset around each test so no fake leaks into other tests.
"""
from __future__ import annotations

from typing import Any

import pytest

import app.worker.queue as taskqueue
from app.core.config import get_settings


class FakeRedis:
    """Command surface used by the queue helpers; records aclose()."""

    def __init__(self) -> None:
        self.closed = False
        self.commands: list[tuple[str, tuple[Any, ...]]] = []

    async def aclose(self) -> None:
        self.closed = True

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.commands.append(("set", (key, value, ex)))
        return True

    async def get(self, key: str) -> str | None:
        self.commands.append(("get", (key,)))
        return None

    async def exists(self, key: str) -> int:
        self.commands.append(("exists", (key,)))
        return 0

    async def publish(self, channel: str, message: str) -> int:
        self.commands.append(("publish", (channel, message)))
        return 0


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    taskqueue._redis_client = None
    clients: list[FakeRedis] = []
    from_url_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def from_url(*args: Any, **kwargs: Any) -> FakeRedis:
        from_url_calls.append((args, kwargs))
        client = FakeRedis()
        clients.append(client)
        return client

    monkeypatch.setattr(taskqueue.aioredis, "from_url", from_url)
    yield {"clients": clients, "from_url_calls": from_url_calls}
    taskqueue._redis_client = None


async def test_helpers_share_one_client(fake_pool) -> None:
    await taskqueue.request_cancel("t1")
    assert await taskqueue.is_cancelled("t1") is False
    await taskqueue.cache_set("k", "v")
    assert await taskqueue.cache_get("k") is None
    await taskqueue.publish_event("t1", {"status": "translating"})

    clients = fake_pool["clients"]
    assert len(clients) == 1, "every helper must reuse the one lazily created client"
    assert clients[0].closed is False


async def test_client_created_with_documented_options(fake_pool) -> None:
    await taskqueue.request_cancel("t1")

    args, kwargs = fake_pool["from_url_calls"][0]
    assert args == (get_settings().redis_url,)
    assert kwargs == {"decode_responses": True}


async def test_close_redis_closes_and_next_call_recreates(fake_pool) -> None:
    await taskqueue.request_cancel("t1")
    assert len(fake_pool["clients"]) == 1

    await taskqueue.close_redis()
    assert fake_pool["clients"][0].closed is True

    await taskqueue.request_cancel("t2")
    assert len(fake_pool["clients"]) == 2
    assert fake_pool["clients"][1].closed is False
