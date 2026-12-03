"""Translation task handler: runs the TranslationEngine for one queued task.

State machine (per docs/API_CONTRACTS.md):
queued -> downloading -> extracting -> processing -> translating ->
generating_pdf -> completed | failed | cancelled

The engine owns the domain work; this handler owns DB status transitions,
SSE events and terminal error/cancel bookkeeping.
"""
from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.models.translation import TranslationResult, TranslationTask
from app.translation.engine import (
    TranslationEngine,
    TranslationEngineError,
    TranslationRunResult,
)
from app.translation.providers.base import ProviderError
from app.worker import queue as taskqueue
from app.worker.handlers import register
from app.worker.task_state import TaskCancelled, cancel_task, fail_task, update_status

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


async def handle_translation(session: AsyncSession, task_id: str) -> None:
    task = await session.get(TranslationTask, task_id)
    if task is None:
        logger.error("Translation task %s not found; skipping", task_id)
        return
    if task.status in TERMINAL_STATUSES:
        logger.info("Task %s already terminal (%s); skipping", task_id, task.status)
        return
    if await taskqueue.is_cancelled(task_id):
        await cancel_task(session, task_id)
        return
    await taskqueue.clear_cancel(task_id)  # stale flags from previous attempts

    provider = _resolve_provider(task)
    if provider is None:
        await _fail(session, task_id, f"Provider for model '{task.model_id}' is not configured")
        return

    async def on_progress(stage: str, percent: int, message: str | None) -> None:
        await update_status(
            session, task_id, stage, status_message=message, progress_percent=percent
        )

    engine = TranslationEngine(provider)
    try:
        result = await engine.run(
            task_id=task_id,
            arxiv_id=task.arxiv_id,
            target_language=task.target_language,
            model_id=task.model_id,
            settings=dict(task.settings or {}),
            budget_limit_usd=task.budget_limit_usd,
            on_progress=on_progress,
            paper_title=task.paper_title,
            concurrency=get_settings().translation_concurrency,
        )
    except TaskCancelled:
        await cancel_task(session, task_id)
        return
    except ProviderError as exc:
        await _fail(session, task_id, exc.user_message or str(exc))
        return
    except TranslationEngineError as exc:
        await _fail(session, task_id, str(exc))
        return
    except Exception:
        logger.exception("Task %s crashed unexpectedly", task_id)
        await _fail(session, task_id, "Internal translation error; please retry")
        return
    if await taskqueue.is_cancelled(task.id):
        await cancel_task(session, task_id)
        return
    await _complete(session, task, result)


def _resolve_provider(task: TranslationTask):
    from app.translation.providers.registry import get_registry

    try:
        provider, _model = get_registry().resolve_model_id(task.model_id)
    except ValueError:
        provider = None
    return provider


async def _complete(session: AsyncSession, task: TranslationTask, result: TranslationRunResult) -> None:
    task.actual_cost = result.actual_cost
    task.tokens_used = result.tokens_used
    task.status_message = result.status_message
    session.add(
        TranslationResult(
            task_id=task.id,
            file_path=result.file_path,
            file_size=result.file_size,
            pages=result.pages,
            mode=result.mode,
        )
    )
    await update_status(
        session, task.id, "completed",
        status_message=result.status_message or "Translation completed",
        progress_percent=100,
    )


async def _fail(session: AsyncSession, task_id: str, message: str) -> None:
    await fail_task(session, task_id, message)


register("translation", handle_translation)
