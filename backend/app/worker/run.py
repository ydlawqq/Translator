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

from app.core.config import get_settings
from app.db.base import SessionLocal, dispose_engine, init_db
from app.worker import queue as taskqueue
from app.worker.handlers import get_handlers

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
logger = logging.getLogger("worker")


class Worker:
    def __init__(self) -> None:
        self.running = True
        self.active_tasks: set[str] = set()

    def stop(self) -> None:
        self.running = False

    async def process_one(self, task_id: str) -> None:
        handlers = get_handlers()
        handler = handlers.get("translation")
        if handler is None:
            logger.error("No translation handler registered")
            return
        self.active_tasks.add(task_id)
        try:
            async with SessionLocal() as session:
                await handler(session, task_id)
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
            logger.info("Waiting for %s active tasks", len(self.active_tasks))
            while self.active_tasks:
                await asyncio.sleep(0.5)
        await dispose_engine()
        logger.info("Worker stopped")


async def main() -> None:
    worker = Worker()
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
