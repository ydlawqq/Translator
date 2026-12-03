"""Redis helpers: queue, task events (pub/sub), cancel flags, translation block cache.

One lazily created process-wide client backs every helper; close_redis()
releases it at process shutdown.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import redis.asyncio as aioredis

from app.core.config import get_settings

logger = logging.getLogger(__name__)

QUEUE_KEY = "queue:translations"
EVENT_CHANNEL_PREFIX = "task-events:"
CANCEL_PREFIX = "task-cancel:"
CACHE_PREFIX = "trcache:"

_redis_client: aioredis.Redis | None = None


def _redis() -> aioredis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = aioredis.from_url(get_settings().redis_url, decode_responses=True)
    return _redis_client


async def close_redis() -> None:
    """Close the shared client; the next _redis() call creates a fresh one."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


async def enqueue_task(task_id: str) -> None:
    await _redis().rpush(QUEUE_KEY, task_id)


async def dequeue_task(timeout: int = 5) -> str | None:
    result = await _redis().blpop(QUEUE_KEY, timeout=timeout)
    if result is None:
        return None
    _, task_id = result
    return task_id


async def queued_task_ids() -> list[str]:
    return await _redis().lrange(QUEUE_KEY, 0, -1)


async def publish_event(task_id: str, event: dict[str, Any]) -> None:
    await _redis().publish(EVENT_CHANNEL_PREFIX + task_id, json.dumps(event, default=str))


async def subscribe_events(task_id: str) -> AsyncIterator[dict[str, Any]]:
    """Yield events for a task. Caller is responsible for breaking the loop."""
    r = _redis()
    pubsub = r.pubsub()
    try:
        await pubsub.subscribe(EVENT_CHANNEL_PREFIX + task_id)
        # allow subscription to propagate
        await asyncio.sleep(0.05)
        async for message in pubsub.listen():
            if message["type"] != "message":
                continue
            yield json.loads(message["data"])
    finally:
        await pubsub.unsubscribe(EVENT_CHANNEL_PREFIX + task_id)
        await pubsub.aclose()


async def request_cancel(task_id: str) -> None:
    await _redis().set(CANCEL_PREFIX + task_id, "1", ex=86400)


async def is_cancelled(task_id: str) -> bool:
    return await _redis().exists(CANCEL_PREFIX + task_id) > 0


async def clear_cancel(task_id: str) -> None:
    await _redis().delete(CANCEL_PREFIX + task_id)


async def cache_get(key: str) -> str | None:
    return await _redis().get(CACHE_PREFIX + key)


async def cache_set(key: str, value: str) -> None:
    await _redis().set(CACHE_PREFIX + key, value, ex=get_settings().translation_cache_ttl)


async def ping() -> bool:
    try:
        return await _redis().ping()
    except Exception:
        return False
