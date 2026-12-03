"""Translation API routes against the contract (docs/API_CONTRACTS.md).

Runs the real ASGI app with in-memory SQLite (conftest api_client); registry,
arXiv client, queue and cost estimator are faked. No network, no Redis.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import TranslationProviderConfig
from app.core.storage import LocalStorage
from app.db.models.translation import TranslationResult, TranslationTask
from app.llm.openai_compat import LLMConnectionError
from app.schemas.translation import (
    DEFAULT_MAX_BLOCKS_PER_CALL,
    EstimateCostResponse,
    TranslationCreateRequest,
    TranslationSettings,
)
from app.translation.providers.registry import ProviderRegistry


def make_registry() -> ProviderRegistry:
    config = TranslationProviderConfig(
        id="prov",
        name="Prov",
        api_key="key",
        base_url="https://offline.invalid/v1",
        models=["m1", "m2"],
        prices={"m1": (0.1, 0.2)},
    )
    registry = ProviderRegistry([config])

    class OfflineClient:
        async def __aenter__(self) -> "OfflineClient":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def list_models(self) -> list[dict]:
            raise LLMConnectionError("offline in tests")

    registry._providers["prov"]._client = lambda model: OfflineClient()  # type: ignore[method-assign]
    return registry


class FakeArxivApi:
    def __init__(self, metadata: Any = True, fail: bool = False) -> None:
        self.metadata = metadata
        self.fail = fail

    async def get_metadata(self, arxiv_id: str) -> Any:
        from app.schemas.common import PaperSchema

        if self.fail:
            raise RuntimeError("arxiv down")
        if self.metadata is None:
            return None
        return PaperSchema(arxiv_id=arxiv_id, title="A Study of Things")

    async def fetch_source(self, arxiv_id: str) -> bytes | None:
        return None

    async def fetch_pdf(self, arxiv_id: str) -> bytes:
        return b""


@pytest.fixture
def client(api_client):
    """Local alias for the shared conftest ASGI client."""
    return api_client


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> ProviderRegistry:
    reg = make_registry()
    monkeypatch.setattr("app.api.routes.translation.get_registry", lambda: reg)
    return reg


@pytest.fixture
def arxiv_ok(monkeypatch: pytest.MonkeyPatch) -> FakeArxivApi:
    fake = FakeArxivApi()
    monkeypatch.setattr("app.api.routes.translation.get_arxiv_client", lambda: fake)
    return fake


@pytest.fixture
def enqueued(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def fake_enqueue(task_id: str) -> None:
        calls.append(task_id)

    monkeypatch.setattr("app.worker.queue.enqueue_task", fake_enqueue)
    return calls


async def _create_task(client, arxiv_id="2401.12345", language="ru", model_id="prov/m1", **extra) -> dict:
    payload = {"arxiv_id": arxiv_id, "target_language": language, "model_id": model_id, **extra}
    response = await client.post("/api/translations", json=payload)
    assert response.status_code == 202, response.text
    return response.json()


class TestSettingsContract:
    def test_max_blocks_per_call_defaults_to_12(self) -> None:
        request = TranslationCreateRequest.model_validate(
            {"arxiv_id": "2401.12345", "target_language": "ru", "model_id": "prov/m1"}
        )
        assert request.settings is not None
        assert request.settings.max_blocks_per_call == DEFAULT_MAX_BLOCKS_PER_CALL
        assert TranslationSettings().max_blocks_per_call == DEFAULT_MAX_BLOCKS_PER_CALL

    def test_zero_max_blocks_per_call_rejected(self) -> None:
        with pytest.raises(ValidationError):
            TranslationSettings(max_blocks_per_call=0)
        with pytest.raises(ValidationError):
            TranslationCreateRequest.model_validate(
                {
                    "arxiv_id": "2401.12345",
                    "target_language": "ru",
                    "model_id": "prov/m1",
                    "settings": {"max_blocks_per_call": 0},
                }
            )


class TestCatalogue:
    async def test_languages(self, client) -> None:
        response = await client.get("/api/translation/languages")
        assert response.status_code == 200
        data = response.json()
        codes = [l["code"] for l in data["languages"]]
        assert codes == ["ru", "en", "de", "fr", "es", "it", "pt", "zh", "ja", "ko"]
        assert data["languages"][0]["name"] == "Русский"

    async def test_providers(self, client, registry) -> None:
        response = await client.get("/api/translation/providers")
        assert response.status_code == 200
        providers = response.json()["providers"]
        assert len(providers) == 1
        assert providers[0]["id"] == "prov"
        assert providers[0]["available"] is True
        assert providers[0]["models_count"] == 2

    async def test_models_all_and_filtered(self, client, registry) -> None:
        response = await client.get("/api/translation/models")
        assert response.status_code == 200
        models = response.json()["models"]
        assert {m["model_id"] for m in models} == {"prov/m1", "prov/m2"}
        assert models[0]["provider_id"] == "prov"
        assert models[0]["display_name"] == "m1"
        pricing = models[0]["pricing"]
        assert pricing is not None and pricing["currency"] == "USD"
        assert models[1]["pricing"] is None  # prices not configured -> null

        filtered = await client.get("/api/translation/models", params={"provider_id": "prov"})
        assert filtered.status_code == 200
        assert len(filtered.json()["models"]) == 2
        empty = await client.get("/api/translation/models", params={"provider_id": "ghost"})
        assert empty.status_code == 200
        assert empty.json()["models"] == []

    async def test_model_detail_and_404(self, client, registry) -> None:
        ok = await client.get("/api/translation/models/prov%2Fm1")
        assert ok.status_code == 200
        assert ok.json()["model_id"] == "prov/m1"
        assert ok.json()["context_window"] is None
        missing = await client.get("/api/translation/models/prov%2Fnope")
        assert missing.status_code == 404
        bad = await client.get("/api/translation/models/noslash")
        assert bad.status_code == 400


class TestEstimate:
    async def test_estimate_ok(self, client, registry, arxiv_ok, monkeypatch) -> None:
        async def fake_estimate(provider, arxiv_id, target_language, model_id, **kw):
            return EstimateCostResponse(
                model_id=model_id,
                arxiv_id=arxiv_id,
                estimated_input_tokens=18000,
                estimated_output_tokens=20000,
                estimated_cost=0.033,
                cost_estimation_available=True,
            )

        monkeypatch.setattr("app.api.routes.translation.estimate_document_cost", fake_estimate)
        response = await client.post(
            "/api/translation/estimate-cost",
            json={"model_id": "prov/m1", "arxiv_id": "2401.12345", "target_language": "ru"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["cost_estimation_available"] is True
        assert data["estimated_cost"] == pytest.approx(0.033)

    async def test_estimate_bad_language(self, client, registry) -> None:
        response = await client.post(
            "/api/translation/estimate-cost",
            json={"model_id": "prov/m1", "arxiv_id": "x", "target_language": "zz"},
        )
        assert response.status_code == 400

    async def test_estimate_bad_model(self, client, registry) -> None:
        response = await client.post(
            "/api/translation/estimate-cost",
            json={"model_id": "ghost/m", "arxiv_id": "x", "target_language": "ru"},
        )
        assert response.status_code in (400, 503)

    async def test_estimate_paper_unknown(self, client, registry) -> None:
        from app.translation.engine import PaperNotFoundError

        async def fake_estimate(provider, arxiv_id, target_language, model_id, **kw):
            raise PaperNotFoundError("not found")

        monkeypatch = None  # noqa: F841 - patch below via direct attribute
        import app.api.routes.translation as routes

        original = routes.estimate_document_cost
        routes.estimate_document_cost = fake_estimate
        try:
            response = await client.post(
                "/api/translation/estimate-cost",
                json={"model_id": "prov/m1", "arxiv_id": "1", "target_language": "ru"},
            )
            assert response.status_code == 404
        finally:
            routes.estimate_document_cost = original

    async def test_estimate_arxiv_down(self, client, registry, monkeypatch) -> None:
        fake = FakeArxivApi(fail=True)
        monkeypatch.setattr("app.api.routes.translation.get_arxiv_client", lambda: fake)
        from app.translation.engine import ArxivUnavailableError

        async def fake_estimate(provider, arxiv_id, target_language, model_id, **kw):
            raise ArxivUnavailableError("arxiv down")

        monkeypatch.setattr("app.api.routes.translation.estimate_document_cost", fake_estimate)
        response = await client.post(
            "/api/translation/estimate-cost",
            json={"model_id": "prov/m1", "arxiv_id": "1", "target_language": "ru"},
        )
        assert response.status_code == 502


class TestCreateTask:
    async def test_create_202_and_row_persisted(
        self, client, db_session, registry, arxiv_ok, enqueued
    ) -> None:
        data = await _create_task(client, budget_limit_usd=0.5)
        assert data["status"] == "queued"
        assert data["detail"] is None
        assert enqueued == [data["task_id"]]

        from sqlalchemy import select

        rows = (await db_session.execute(select(TranslationTask))).scalars().all()
        assert len(rows) == 1
        task = rows[0]
        assert task.arxiv_id == "2401.12345"
        assert task.target_language == "ru"
        assert task.model_id == "prov/m1"
        assert task.paper_title == "A Study of Things"
        assert task.budget_limit_usd == 0.5
        assert task.status == "queued"
        assert task.settings["chunk_char_limit"] == 6000

    async def test_create_bad_language(self, client, registry, arxiv_ok) -> None:
        response = await client.post(
            "/api/translations",
            json={"arxiv_id": "x", "target_language": "zz", "model_id": "prov/m1"},
        )
        assert response.status_code == 400

    async def test_create_model_unavailable_503(self, client, registry, arxiv_ok) -> None:
        response = await client.post(
            "/api/translations",
            json={"arxiv_id": "x", "target_language": "ru", "model_id": "prov/unknown"},
        )
        assert response.status_code == 503
        assert "no automatic switching" in response.json()["detail"].lower()

    async def test_create_unconfigured_provider_503(self, client, registry, arxiv_ok) -> None:
        response = await client.post(
            "/api/translations",
            json={"arxiv_id": "x", "target_language": "ru", "model_id": "ghost/m"},
        )
        assert response.status_code == 503

    async def test_create_paper_unknown_404(self, client, registry, monkeypatch) -> None:
        fake = FakeArxivApi(metadata=None)
        monkeypatch.setattr("app.api.routes.translation.get_arxiv_client", lambda: fake)
        response = await client.post(
            "/api/translations",
            json={"arxiv_id": "1", "target_language": "ru", "model_id": "prov/m1"},
        )
        assert response.status_code == 404

    async def test_create_arxiv_down_502(self, client, registry, monkeypatch) -> None:
        fake = FakeArxivApi(fail=True)
        monkeypatch.setattr("app.api.routes.translation.get_arxiv_client", lambda: fake)
        response = await client.post(
            "/api/translations",
            json={"arxiv_id": "1", "target_language": "ru", "model_id": "prov/m1"},
        )
        assert response.status_code == 502

    async def test_create_duplicate_active_409(
        self, client, db_session, registry, arxiv_ok, enqueued
    ) -> None:
        db_session.add(
            TranslationTask(
                arxiv_id="2401.12345",
                target_language="ru",
                model_id="prov/m1",
                status="translating",
            )
        )
        await db_session.commit()
        response = await client.post(
            "/api/translations",
            json={"arxiv_id": "2401.12345", "target_language": "ru", "model_id": "prov/m1"},
        )
        assert response.status_code == 409


class TestListAndDetail:
    async def test_list_newest_first(self, client, db_session) -> None:
        t1 = TranslationTask(arxiv_id="1", target_language="ru", model_id="prov/m1", status="completed")
        t2 = TranslationTask(arxiv_id="2", target_language="en", model_id="prov/m2", status="queued")
        db_session.add_all([t1, t2])
        await db_session.commit()
        response = await client.get("/api/translations")
        assert response.status_code == 200
        items = response.json()["translations"]
        assert len(items) == 2
        assert {i["arxiv_id"] for i in items} == {"1", "2"}
        assert items[0]["created_at"] >= items[1]["created_at"]

    async def test_detail_with_result(self, client, db_session) -> None:
        task = TranslationTask(
            arxiv_id="9",
            target_language="ru",
            model_id="prov/m1",
            status="completed",
            progress_percent=100,
            tokens_used={"prompt_tokens": 10, "completion_tokens": 5},
            actual_cost=0.01,
        )
        db_session.add(task)
        await db_session.flush()
        db_session.add(
            TranslationResult(
                task_id=task.id, file_path="translations/x/translated.pdf",
                file_size=1234, pages=3, mode="latex",
            )
        )
        await db_session.commit()

        response = await client.get(f"/api/translations/{task.id}")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "completed"
        assert data["tokens_used"] == {"prompt_tokens": 10, "completion_tokens": 5}
        assert data["result"]["download_url"] == f"/api/translations/{task.id}/download"
        assert data["result"]["pages"] == 3
        assert data["result"]["mode"] == "latex"
        assert data["result"]["file_size"] == 1234

    async def test_detail_404(self, client) -> None:
        assert (await client.get("/api/translations/nope")).status_code == 404


class TestCancel:
    async def test_cancel_queued(self, client, db_session, monkeypatch) -> None:
        cancel_calls: list[str] = []
        published: list[dict] = []

        async def fake_request_cancel(task_id: str) -> None:
            cancel_calls.append(task_id)

        async def fake_publish(task_id: str, event: dict) -> None:
            published.append(event)

        monkeypatch.setattr("app.worker.queue.request_cancel", fake_request_cancel)
        monkeypatch.setattr("app.worker.queue.publish_event", fake_publish)
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="queued")
        db_session.add(task)
        await db_session.commit()

        response = await client.post(f"/api/translations/{task.id}/cancel")
        assert response.status_code == 200
        data = response.json()
        assert data == {"task_id": task.id, "status": "cancelled", "detail": None}
        assert cancel_calls == [task.id]
        await db_session.refresh(task)
        assert task.status == "cancelled"
        assert published and published[-1]["status"] == "cancelled"

    async def test_cancel_running_is_immediate(self, client, db_session, monkeypatch) -> None:
        async def fake_request_cancel(task_id: str) -> None:
            return None

        async def fake_publish(task_id: str, event: dict) -> None:
            return None

        monkeypatch.setattr("app.worker.queue.request_cancel", fake_request_cancel)
        monkeypatch.setattr("app.worker.queue.publish_event", fake_publish)
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="translating")
        db_session.add(task)
        await db_session.commit()
        response = await client.post(f"/api/translations/{task.id}/cancel")
        data = response.json()
        assert data["status"] == "cancelled"
        await db_session.refresh(task)
        assert task.status == "cancelled"

    async def test_cancel_terminal_409(self, client, db_session) -> None:
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="completed")
        db_session.add(task)
        await db_session.commit()
        response = await client.post(f"/api/translations/{task.id}/cancel")
        assert response.status_code == 409

    async def test_cancel_404(self, client) -> None:
        assert (await client.post("/api/translations/ghost/cancel")).status_code == 404


class TestRetry:
    async def test_retry_from_failed_creates_new_task(
        self, client, db_session, registry, arxiv_ok, enqueued
    ) -> None:
        old = TranslationTask(
            arxiv_id="5", target_language="de", model_id="prov/m2",
            status="failed", error="boom",
            settings={"mode": "auto", "chunk_char_limit": 6000, "keep_glossary": True, "max_blocks_per_call": 1},
            budget_limit_usd=1.0,
        )
        db_session.add(old)
        await db_session.commit()
        response = await client.post(f"/api/translations/{old.id}/retry")
        assert response.status_code == 202
        data = response.json()
        assert data["task_id"] != old.id
        assert data["status"] == "queued"
        assert enqueued == [data["task_id"]]

        new_task = await db_session.get(TranslationTask, data["task_id"])
        assert new_task is not None
        assert new_task.arxiv_id == "5"
        assert new_task.target_language == "de"
        assert new_task.model_id == "prov/m2"
        assert new_task.budget_limit_usd == 1.0

    async def test_retry_not_allowed_when_active(self, client, db_session) -> None:
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="queued")
        db_session.add(task)
        await db_session.commit()
        assert (await client.post(f"/api/translations/{task.id}/retry")).status_code == 409

    async def test_retry_404(self, client) -> None:
        assert (await client.post("/api/translations/ghost/retry")).status_code == 404


class TestDownload:
    async def test_download_404_when_not_completed(self, client, db_session) -> None:
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="translating")
        db_session.add(task)
        await db_session.commit()
        response = await client.get(f"/api/translations/{task.id}/download")
        assert response.status_code == 404

    async def test_download_completed(self, client, db_session, monkeypatch, tmp_path) -> None:
        storage = LocalStorage(tmp_path / "storage")
        monkeypatch.setattr("app.api.routes.translation.get_storage", lambda: storage)
        pdf = b"%PDF-1.4 fake bytes for download test"

        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="completed")
        db_session.add(task)
        await db_session.flush()
        file_path = f"translations/{task.id}/translated.pdf"
        storage.write(file_path.split("/"), pdf)
        db_session.add(
            TranslationResult(
                task_id=task.id, file_path=file_path,
                file_size=len(pdf), pages=1, mode="latex",
            )
        )
        await db_session.commit()

        response = await client.get(f"/api/translations/{task.id}/download")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/pdf"
        assert "attachment" in response.headers["content-disposition"]
        assert response.content == pdf

    async def test_download_path_traversal_rejected(self, client, db_session, monkeypatch, tmp_path) -> None:
        storage = LocalStorage(tmp_path / "storage")
        monkeypatch.setattr("app.api.routes.translation.get_storage", lambda: storage)
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="completed")
        db_session.add(task)
        await db_session.flush()
        db_session.add(
            TranslationResult(
                task_id=task.id, file_path="../../etc/passwd", file_size=1, pages=1, mode="pdf",
            )
        )
        await db_session.commit()
        response = await client.get(f"/api/translations/{task.id}/download")
        assert response.status_code == 404


class TestEvents:
    async def test_sse_stream_to_terminal(self, client, db_session, monkeypatch) -> None:
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="queued")
        db_session.add(task)
        await db_session.commit()

        async def fake_subscribe(task_id: str):
            yield {"task_id": task_id, "status": "translating", "progress_percent": 50, "status_message": "Block 1/2"}
            yield {"task_id": task_id, "status": "completed", "progress_percent": 100, "status_message": None}

        monkeypatch.setattr("app.worker.queue.subscribe_events", fake_subscribe)

        lines: list[str] = []
        async with client.stream("GET", f"/api/translations/{task.id}/events") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            async for line in response.aiter_lines():
                lines.append(line)

        text = "\n".join(lines)
        assert "event: status" in text
        assert "event: done" in text
        # first event is the DB snapshot with the current status
        first_data_line = next(l for l in lines if l.startswith("data:"))
        snapshot = json.loads(first_data_line[5:])
        assert snapshot["status"] == "queued"
        # "done" is the final event of the stream
        event_lines = [i for i, l in enumerate(lines) if l.startswith("event:")]
        assert event_lines[-1] == lines.index("event: done")
        assert "completed" in lines[event_lines[-1] + 1]

    async def test_sse_already_terminal(self, client, db_session) -> None:
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="failed", error="x")
        db_session.add(task)
        await db_session.commit()

        async def fail_subscribe(task_id: str):
            yield {}
            raise AssertionError("must not subscribe for terminal tasks")

        lines = []
        async with client.stream("GET", f"/api/translations/{task.id}/events") as response:
            async for line in response.aiter_lines():
                lines.append(line)
        text = "\n".join(lines)
        assert "event: status" in text
        assert "event: error" in text


class TestWorkerHandler:
    """handle_translation end-to-end with a fake engine (no Redis, no LLM)."""

    @pytest.fixture
    def handler_env(self, monkeypatch):
        import app.worker.handlers.translation as handler_module
        from app.translation.engine import TranslationRunResult

        published: list[dict] = []

        async def fake_publish(task_id: str, event: dict) -> None:
            published.append(event)

        async def fake_is_cancelled(task_id: str) -> bool:
            return False

        async def fake_clear_cancel(task_id: str) -> None:
            return None

        monkeypatch.setattr("app.worker.queue.publish_event", fake_publish)
        monkeypatch.setattr("app.worker.queue.is_cancelled", fake_is_cancelled)
        monkeypatch.setattr("app.worker.queue.clear_cancel", fake_clear_cancel)

        state: dict[str, Any] = {"run_calls": [], "result": None, "error": None, "published": published}

        class FakeEngine:
            def __init__(self, provider) -> None:
                state["provider"] = provider

            async def run(self, **kwargs) -> TranslationRunResult:
                state["run_calls"].append(kwargs)
                on_progress = kwargs["on_progress"]
                await on_progress("downloading", 5, "fetching")
                if state["error"] is not None:
                    raise state["error"]
                return state["result"]

        monkeypatch.setattr(handler_module, "TranslationEngine", FakeEngine)
        state["result"] = TranslationRunResult(
            file_path="translations/x/translated.pdf",
            file_size=100, pages=2, mode="latex",
            tokens_used={"prompt_tokens": 3, "completion_tokens": 4},
            actual_cost=0.01,
        )
        return state

    async def _run_handler(self, db_session, task: TranslationTask):
        from app.worker.handlers.translation import handle_translation

        db_session.add(task)
        await db_session.commit()
        await handle_translation(db_session, task.id)
        await db_session.refresh(task)
        return task

    async def test_completes_task_and_writes_result(
        self, db_session, handler_env, monkeypatch
    ) -> None:
        registry = make_registry()
        monkeypatch.setattr(
            "app.translation.providers.registry.get_registry", lambda: registry
        )
        task = TranslationTask(
            arxiv_id="1", target_language="ru", model_id="prov/m1", status="queued",
            settings={"chunk_char_limit": 6000}, budget_limit_usd=None,
        )
        finished = await self._run_handler(db_session, task)
        assert finished.status == "completed"
        assert finished.progress_percent == 100
        assert finished.actual_cost == 0.01
        assert finished.tokens_used["prompt_tokens"] == 3
        assert finished.started_at is not None
        assert finished.finished_at is not None

        from sqlalchemy import select

        results = (
            (await db_session.execute(select(TranslationResult)))
            .scalars().all()
        )
        assert len(results) == 1
        assert results[0].task_id == task.id
        assert results[0].mode == "latex"

    async def test_stage_transitions_via_progress(
        self, db_session, handler_env, monkeypatch
    ) -> None:
        from sqlalchemy import select

        registry = make_registry()
        monkeypatch.setattr(
            "app.translation.providers.registry.get_registry", lambda: registry
        )
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="prov/m1", status="queued")
        await self._run_handler(db_session, task)
        # intermediate on_progress calls left DB traces only via final state;
        # the events list is the stage log
        statuses = [e["status"] for e in handler_env.get("published", [])]
        assert statuses[0] == "downloading"
        assert statuses[-1] == "completed"

    async def test_engine_error_fails_task(self, db_session, handler_env, monkeypatch) -> None:
        from app.translation.engine import TranslationEngineError

        registry = make_registry()
        monkeypatch.setattr(
            "app.translation.providers.registry.get_registry", lambda: registry
        )
        handler_env["error"] = TranslationEngineError("budget blown")
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="prov/m1", status="queued")
        finished = await self._run_handler(db_session, task)
        assert finished.status == "failed"
        assert "budget blown" in (finished.status_message or "")

    async def test_provider_error_fails_with_user_message(
        self, db_session, handler_env, monkeypatch
    ) -> None:
        from app.translation.providers.base import ProviderError

        registry = make_registry()
        monkeypatch.setattr(
            "app.translation.providers.registry.get_registry", lambda: registry
        )
        handler_env["error"] = ProviderError(
            "Provider returned 429: quota exceeded",
            user_message="Translation provider returned an error (429)",
        )
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="prov/m1", status="queued")
        finished = await self._run_handler(db_session, task)
        assert finished.status == "failed"
        assert finished.status_message == "Translation provider returned an error (429)"

    async def test_cancelled_flag_cancels(self, db_session, handler_env, monkeypatch) -> None:
        async def cancelled(task_id: str) -> bool:
            return True

        monkeypatch.setattr("app.worker.queue.is_cancelled", cancelled)
        registry = make_registry()
        monkeypatch.setattr(
            "app.translation.providers.registry.get_registry", lambda: registry
        )
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="prov/m1", status="queued")
        finished = await self._run_handler(db_session, task)
        assert finished.status == "cancelled"
        assert handler_env["run_calls"] == [], "engine must not run for cancelled tasks"

    async def test_skips_terminal_task(self, db_session, handler_env) -> None:
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="prov/m1", status="completed")
        finished = await self._run_handler(db_session, task)
        assert finished.status == "completed"
        assert handler_env["run_calls"] == []

    async def test_unconfigured_provider_fails(self, db_session, handler_env, monkeypatch) -> None:
        monkeypatch.setattr(
            "app.translation.providers.registry.get_registry", lambda: ProviderRegistry([])
        )
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="ghost/m", status="queued")
        finished = await self._run_handler(db_session, task)
        assert finished.status == "failed"
        assert "ghost" in (finished.status_message or "")
        assert handler_env["run_calls"] == []


class TestStatusGuard:
    async def test_terminal_status_not_resurrected(self, db_session, monkeypatch) -> None:
        from app.worker.task_state import update_status

        async def fake_publish(task_id: str, event: dict) -> None:
            return None

        monkeypatch.setattr("app.worker.queue.publish_event", fake_publish)
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="completed")
        db_session.add(task)
        await db_session.commit()

        await update_status(
            db_session, task.id, "translating",
            status_message="late worker update", progress_percent=70,
        )
        await db_session.refresh(task)
        assert task.status == "completed"

    async def test_terminal_guard_survives_stale_session_object(
        self, db_session, monkeypatch
    ) -> None:
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

        from app.worker.task_state import update_status

        async def fake_publish(task_id: str, event: dict) -> None:
            return None

        monkeypatch.setattr("app.worker.queue.publish_event", fake_publish)
        task = TranslationTask(arxiv_id="1", target_language="ru", model_id="m", status="translating")
        db_session.add(task)
        await db_session.commit()

        # Another process marks the task terminal while this session holds
        # a stale identity-mapped object with the old status.
        maker = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
        async with maker() as other:
            other_task = await other.get(TranslationTask, task.id)
            other_task.status = "cancelled"
            await other.commit()

        await update_status(db_session, task.id, "completed", status_message="late finish")
        await db_session.refresh(task)
        assert task.status == "cancelled"
