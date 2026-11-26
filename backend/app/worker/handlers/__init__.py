"""Handler registry for background tasks.

The translation handler is implemented by the Translation subagent in
app/worker/handlers/translation.py as `async def handle_translation(session, task_id)`.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

Handler = Callable[[Any, str], Awaitable[None]]

_registry: dict[str, Handler] = {}


def register(name: str, handler: Handler) -> None:
    _registry[name] = handler


def get_handlers() -> dict[str, Handler]:
    # Import late so registration happens on first use.
    from app.worker.handlers import translation as _translation  # noqa: F401

    return dict(_registry)
