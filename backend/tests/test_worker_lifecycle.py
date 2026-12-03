"""Worker lifecycle: orphan recovery after restart, prompt interrupt of active tasks."""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.base import Base
from app.db.models.translation import TranslationTask


@pytest.fixture
async def worker_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr("app.worker.run.SessionLocal", maker)
    yield maker
    await engine.dispose()


@pytest.fixture
def queue_mocks(monkeypatch) -> dict[str, Any]:
    state: dict[str, Any] = {"queued_ids": [], "cancelled": set(), "published": []}

    async def fake_publish(task_id: str, event: dict) -> None:
        state["published"].append(event)

    async def fake_queued_task_ids() -> list[str]:
        return list(state["queued_ids"])

    async def fake_is_cancelled(task_id: str) -> bool:
        return task_id in state["cancelled"]

    async def fake_clear_cancel(task_id: str) -> None:
        state["cancelled"].discard(task_id)

    async def fake_request_cancel(task_id: str) -> None:
        state["cancelled"].add(task_id)

    monkeypatch.setattr("app.worker.queue.publish_event", fake_publish)
    monkeypatch.setattr("app.worker.queue.queued_task_ids", fake_queued_task_ids)
    monkeypatch.setattr("app.worker.queue.is_cancelled", fake_is_cancelled)
    monkeypatch.setattr("app.worker.queue.clear_cancel", fake_clear_cancel)
    monkeypatch.setattr("app.worker.queue.request_cancel", fake_request_cancel)
    return state


async def _add_task(maker, status: str) -> str:
    async with maker() as session:
        task = TranslationTask(
            arxiv_id="1", target_language="ru", model_id="m",
            settings={"mode": "auto"}, status=status,
        )
        session.add(task)
        await session.commit()
        return task.id


class TestRecoverOrphanedTasks:
    async def test_midflight_task_failed_after_restart(self, worker_db, queue_mocks) -> None:
        from app.worker.run import ORPHAN_RECOVERY_MESSAGE, recover_orphaned_tasks

        task_id = await _add_task(worker_db, status="translating")

        recovered = await recover_orphaned_tasks()

        assert recovered == 1
        async with worker_db() as session:
            task = await session.get(TranslationTask, task_id)
            assert task.status == "failed"
            assert task.status_message == ORPHAN_RECOVERY_MESSAGE
            assert task.finished_at is not None

    async def test_queued_task_in_redis_queue_left_alone(self, worker_db, queue_mocks) -> None:
        from app.worker.run import recover_orphaned_tasks

        task_id = await _add_task(worker_db, status="queued")
        queue_mocks["queued_ids"] = [task_id]

        assert await recover_orphaned_tasks() == 0
        async with worker_db() as session:
            task = await session.get(TranslationTask, task_id)
            assert task.status == "queued"

    async def test_queued_task_missing_from_queue_failed(self, worker_db, queue_mocks) -> None:
        from app.worker.run import recover_orphaned_tasks

        task_id = await _add_task(worker_db, status="queued")
        queue_mocks["queued_ids"] = ["some-other-task"]

        assert await recover_orphaned_tasks() == 1
        async with worker_db() as session:
            task = await session.get(TranslationTask, task_id)
            assert task.status == "failed"

    async def test_terminal_tasks_untouched(self, worker_db, queue_mocks) -> None:
        from app.worker.run import recover_orphaned_tasks

        completed_id = await _add_task(worker_db, status="completed")
        failed_id = await _add_task(worker_db, status="failed")
        cancelled_id = await _add_task(worker_db, status="cancelled")

        assert await recover_orphaned_tasks() == 0
        async with worker_db() as session:
            assert (await session.get(TranslationTask, completed_id)).status == "completed"
            assert (await session.get(TranslationTask, failed_id)).status == "failed"
            assert (await session.get(TranslationTask, cancelled_id)).status == "cancelled"

    async def test_no_tasks_returns_zero(self, worker_db, queue_mocks) -> None:
        from app.worker.run import recover_orphaned_tasks

        assert await recover_orphaned_tasks() == 0


class TestProcessOne:
    @pytest.fixture
    def terminal_calls(self, monkeypatch) -> list[tuple]:
        calls: list[tuple] = []

        async def fake_cancel_task(session, task_id: str) -> None:
            calls.append(("cancel", task_id))

        async def fake_fail_task(session, task_id: str, message: str) -> None:
            calls.append(("fail", task_id, message))

        monkeypatch.setattr("app.worker.run.cancel_task", fake_cancel_task)
        monkeypatch.setattr("app.worker.run.fail_task", fake_fail_task)
        return calls

    @pytest.fixture
    def handler_registry(self, monkeypatch):
        handlers: dict[str, Any] = {}

        async def fake_handler(session, task_id: str) -> None:
            handlers["last_task_id"] = task_id
            handlers["started"].set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                handlers["interrupted"].set()
                raise

        monkeypatch.setattr("app.worker.run.get_handlers", lambda: {"translation": fake_handler})
        return handlers

    def _arm_handler(self, handlers: dict) -> None:
        handlers["started"] = asyncio.Event()
        handlers["interrupted"] = asyncio.Event()

    async def test_user_cancel_interrupts_promptly(
        self, worker_db, queue_mocks, terminal_calls, handler_registry
    ) -> None:
        from app.worker.run import Worker

        self._arm_handler(handler_registry)
        queue_mocks["cancelled"].add("t1")
        worker = Worker()

        started = time.monotonic()
        await asyncio.wait_for(worker.process_one("t1"), timeout=5)
        elapsed = time.monotonic() - started

        assert terminal_calls == [("cancel", "t1")]
        assert handler_registry["interrupted"].is_set()
        assert elapsed < 3, f"cancel took {elapsed:.1f}s; must interrupt long awaits"
        assert "t1" not in worker.active_tasks

    async def test_shutdown_interrupts_active_with_retry_hint(
        self, worker_db, queue_mocks, terminal_calls, handler_registry
    ) -> None:
        from app.worker.run import SHUTDOWN_MESSAGE, Worker

        self._arm_handler(handler_registry)
        worker = Worker()
        worker.stop()

        await asyncio.wait_for(worker.process_one("t1"), timeout=5)

        assert terminal_calls == [("fail", "t1", SHUTDOWN_MESSAGE)]
        assert handler_registry["interrupted"].is_set()

    async def test_fast_handler_completes_without_terminal_calls(
        self, worker_db, queue_mocks, terminal_calls, monkeypatch
    ) -> None:
        from app.worker.run import Worker

        async def quick_handler(session, task_id: str) -> None:
            await asyncio.sleep(0.05)

        monkeypatch.setattr("app.worker.run.get_handlers", lambda: {"translation": quick_handler})
        worker = Worker()

        await asyncio.wait_for(worker.process_one("t1"), timeout=5)

        assert terminal_calls == []
        assert "t1" not in worker.active_tasks


class TestDequeueBackoff:
    async def test_redis_connection_errors_back_off_then_continue(
        self, worker_db, queue_mocks, monkeypatch
    ) -> None:
        import redis.exceptions

        from app.worker.run import Worker

        outcomes: list[Any] = [
            redis.exceptions.ConnectionError("Connection closed by server"),
            redis.exceptions.ConnectionError("Connection closed by server"),
            None,
        ]
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        async def flaky_dequeue(timeout: int = 5) -> str | None:
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            worker.stop()  # dequeue succeeded: the loop may now exit
            return outcome

        monkeypatch.setattr("app.worker.queue.dequeue_task", flaky_dequeue)

        async def noop_init_db() -> None:
            return None

        monkeypatch.setattr("app.worker.run.init_db", noop_init_db)
        worker = Worker(sleep=fake_sleep)

        await asyncio.wait_for(worker.run(), timeout=5)

        assert sleeps == [1.0, 2.0], "transient Redis failures back off 1s then 2s"
