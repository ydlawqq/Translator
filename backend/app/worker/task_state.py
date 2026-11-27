"""Shared helpers for worker handlers: status updates + progress events + cancel checks.

Used by the translation handler; keeps DB state and SSE events in sync.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.translation import TranslationTask
from app.worker import queue as taskqueue

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = ("completed", "failed", "cancelled")


class TaskCancelled(Exception):
    """Raised inside handlers when the user requested cancellation."""


async def check_cancelled(task_id: str) -> None:
    if await taskqueue.is_cancelled(task_id):
        raise TaskCancelled(task_id)


async def update_status(
    session: AsyncSession,
    task_id: str,
    status: str,
    status_message: str | None = None,
    progress_percent: int | None = None,
    event: dict[str, Any] | None = None,
) -> TranslationTask:
    """Persist task status and broadcast an SSE event atomically."""
    task = await session.get(TranslationTask, task_id)
    if task is None:
        raise ValueError(f"Task {task_id} not found")
    await session.refresh(task, ["status"])
    if task.status in TERMINAL_STATUSES and status != task.status:
        # Terminal state is final: late worker updates (possibly holding a stale
        # identity-mapped object) must not resurrect or overwrite it.
        logger.info(
            "Task %s is terminal (%s); ignoring transition to %s",
            task_id, task.status, status,
        )
        return task
    task.status = status
    if status_message is not None:
        task.status_message = status_message
    if progress_percent is not None:
        task.progress_percent = progress_percent
    if status in ("downloading",):
        if task.started_at is None:
            task.started_at = datetime.now(timezone.utc)
    if status in ("completed", "failed", "cancelled"):
        task.finished_at = datetime.now(timezone.utc)
        task.progress_percent = 100 if status == "completed" else task.progress_percent
    await session.commit()
    await session.refresh(task)
    payload: dict[str, Any] = {
        "task_id": task_id,
        "status": status,
        "progress_percent": task.progress_percent,
        "status_message": task.status_message,
    }
    if event:
        payload.update(event)
    await taskqueue.publish_event(task_id, payload)
    logger.info("Task %s -> %s (%s%%)", task_id, status, task.progress_percent)
    return task


async def fail_task(session: AsyncSession, task_id: str, error: str) -> None:
    try:
        await update_status(session, task_id, "failed", status_message=error)
    except Exception:  # pragma: no cover
        logger.exception("Failed to mark task %s as failed", task_id)
    try:
        await taskqueue.clear_cancel(task_id)
    except Exception:  # pragma: no cover
        logger.exception("Could not clear cancel flag for task %s", task_id)


async def cancel_task(session: AsyncSession, task_id: str) -> None:
    try:
        await update_status(
            session, task_id, "cancelled", status_message="Cancelled by user"
        )
    except Exception:  # pragma: no cover
        logger.exception("Failed to mark task %s as cancelled", task_id)
    try:
        await taskqueue.clear_cancel(task_id)
    except Exception:  # pragma: no cover
        logger.exception("Could not clear cancel flag for task %s", task_id)
