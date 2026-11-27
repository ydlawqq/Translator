"""Background worker process entry point.

Runs as a separate container (`python -m app.worker.run`). Pops translation tasks
from the Redis queue and dispatches them to registered handlers.

Framework owned by the main agent; translation pipeline handler lives in
app/worker/handlers/translation.py (Translation subagent zone).
"""
from __future__ import annotations

import asyncio
import logging
import signal

from sqlalchemy import select

from app.core.config import get_settings
from app.db.base import SessionLocal, dispose_engine, init_db
from app.db.models.translation import TranslationTask
from app.worker import queue as taskqueue
from app.worker.handlers import get_handlers
from app.worker.task_state import cancel_task, fail_task

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
logger = logging.getLogger("worker")

TERMINAL_STATUSES = ("completed", "failed", "cancelled")
ORPHAN_RECOVERY_MESSAGE = "Interrupted by worker restart; please retry"
SHUTDOWN_MESSAGE = "Interrupted by worker shutdown; please retry"
CANCEL_POLL_SECONDS = 0.2


async def recover_orphaned_tasks() -> int:
    """Fail tasks left mid-flight by a previous worker process.

    A task stuck in a progress status has no owner anymore (the worker that
    dequeued it is gone) and would spin in the UI forever. Queued tasks are
    left alone unless they are also missing from the Redis queue.
    """
    async with SessionLocal() as session:
        result = await session.execute(
            select(TranslationTask).where(
                TranslationTask.status.notin_(TERMINAL_STATUSES)
            )
        )
        tasks = list(result.scalars())
    if not tasks:
        return 0
    try:
        queued = set(await taskqueue.queued_task_ids())
    except Exception:  # pragma: no cover
        logger.exception("Could not read task queue; assuming it is empty")
        queued = set()
    recovered = 0
    for task in tasks:
        if task.status == "queued" and task.id in queued:
            continue
        async with SessionLocal() as session:
            await fail_task(session, task.id, ORPHAN_RECOVERY_MESSAGE)
        recovered += 1
        logger.warning(
            "Recovered orphaned task %s (was %s)", task.id, task.status
        )
    return recovered


class Worker:
    def __init__(self) -> None:
        self.running = True
        self.active_tasks: set[str] = set()

    def stop(self) -> None:
        self.running = False

    async def _process(self, task_id: str) -> None:
        handlers = get_handlers()
        handler = handlers.get("translation")
        if handler is None:
            logger.error("No translation handler registered")
            return
        async with SessionLocal() as session:
            await handler(session, task_id)

    async def process_one(self, task_id: str) -> None:
        self.active_tasks.add(task_id)
        processing = asyncio.create_task(self._process(task_id))
        try:
            while not processing.done():
                await asyncio.sleep(CANCEL_POLL_SECONDS)
                if processing.done():
                    break
                cancelled = False
                try:
                    cancelled = await taskqueue.is_cancelled(task_id)
                except Exception:  # pragma: no cover
                    logger.exception("Cancel check failed for task %s", task_id)
                if not self.running or cancelled:
                    reason = "shutdown" if not self.running else "user cancel"
                    logger.info("Interrupting task %s (%s)", task_id, reason)
                    processing.cancel()
                    break
            try:
                await processing
            except asyncio.CancelledError:
                async with SessionLocal() as session:
                    if self.running:
                        await cancel_task(session, task_id)
                    else:
                        await fail_task(session, task_id, SHUTDOWN_MESSAGE)
            except Exception:
                logger.exception("Task %s crashed", task_id)
        finally:
            self.active_tasks.discard(task_id)

    async def run(self) -> None:
        settings = get_settings()
        logger.info(
            "Worker started (max_concurrent=%s, timeout=%ss)",
            settings.max_concurrent_translations,
            settings.translation_task_timeout,
        )
        await init_db()
        recovered = await recover_orphaned_tasks()
        if recovered:
            logger.warning(
                "Marked %d orphaned task(s) as failed after restart", recovered
            )
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop)
            except NotImplementedError:  # pragma: no cover (windows)
                pass
        while self.running:
            task_id = await taskqueue.dequeue_task(timeout=5)
            if task_id is None:
                continue
            logger.info("Dequeued translation task %s", task_id)
            while len(self.active_tasks) >= max(1, settings.max_concurrent_translations):
                await asyncio.sleep(0.5)
                if not self.running:
                    break
            if not self.running:
                await taskqueue.enqueue_task(task_id)  # put it back for next start
                break
            asyncio.create_task(self.process_one(task_id))
        if self.active_tasks:
            logger.info("Interrupting %s active tasks for shutdown", len(self.active_tasks))
            deadline = asyncio.get_event_loop().time() + 15.0
            while self.active_tasks and asyncio.get_event_loop().time() < deadline:
                await asyncio.sleep(0.2)
        await dispose_engine()
        logger.info("Worker stopped")


async def main() -> None:
    worker = Worker()
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
