"""Redis helpers: queue, task events (pub/sub), cancel flags, translation block cache."""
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


def _redis() -> aioredis.Redis:
    return aioredis.from_url(get_settings().redis_url, decode_responses=True)


async def enqueue_task(task_id: str) -> None:
    r = _redis()
    try:
        await r.rpush(QUEUE_KEY, task_id)
    finally:
        await r.aclose()


async def dequeue_task(timeout: int = 5) -> str | None:
    r = _redis()
    try:
        result = await r.blpop(QUEUE_KEY, timeout=timeout)
        if result is None:
            return None
        _, task_id = result
        return task_id
    finally:
        await r.aclose()


async def queued_task_ids() -> list[str]:
    r = _redis()
    try:
        return await r.lrange(QUEUE_KEY, 0, -1)
    finally:
        await r.aclose()


async def publish_event(task_id: str, event: dict[str, Any]) -> None:
    r = _redis()
    try:
        await r.publish(EVENT_CHANNEL_PREFIX + task_id, json.dumps(event, default=str))
    finally:
        await r.aclose()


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
        await r.aclose()


async def request_cancel(task_id: str) -> None:
    r = _redis()
    try:
        await r.set(CANCEL_PREFIX + task_id, "1", ex=86400)
    finally:
        await r.aclose()


async def is_cancelled(task_id: str) -> bool:
    r = _redis()
    try:
        return await r.exists(CANCEL_PREFIX + task_id) > 0
    finally:
        await r.aclose()


async def clear_cancel(task_id: str) -> None:
    r = _redis()
    try:
        await r.delete(CANCEL_PREFIX + task_id)
    finally:
        await r.aclose()


async def cache_get(key: str) -> str | None:
    r = _redis()
    try:
        return await r.get(CACHE_PREFIX + key)
    finally:
        await r.aclose()


async def cache_set(key: str, value: str) -> None:
    r = _redis()
    try:
        await r.set(CACHE_PREFIX + key, value, ex=get_settings().translation_cache_ttl)
    finally:
        await r.aclose()


async def ping() -> bool:
    r = _redis()
    try:
        return await r.ping()
    except Exception:
        return False
    finally:
        await r.aclose()
