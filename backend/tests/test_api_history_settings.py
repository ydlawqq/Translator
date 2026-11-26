"""API tests for /api/history and /api/settings."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.common import UserSettings
from app.db.models.search import Paper, SearchQuery
from app.db.models.translation import TranslationResult, TranslationTask


async def seed_history(db_session: AsyncSession) -> tuple[str, str, str]:
    """Two history items with deterministic timestamps; returns their ids + paper id."""
    old = datetime(2024, 1, 1, tzinfo=timezone.utc)
    new = old + timedelta(days=1)

    search = SearchQuery(query="query alpha", total_results=7)
    search.created_at = old
    task = TranslationTask(
        arxiv_id="2401.12345",
        paper_title="My Paper",
        target_language="ru",
        model_id="openai/gpt-4o-mini",
        status="completed",
    )
    task.created_at = new
    db_session.add_all([search, task])
    await db_session.flush()

    paper = Paper(
        arxiv_id="2401.12345v1",
        title="My Paper",
        authors=["A"],
        categories=["cs.AI"],
        version=1,
        pdf_url="https://arxiv.org/pdf/2401.12345v1",
        abs_url="https://arxiv.org/abs/2401.12345",
    )
    result = TranslationResult(
        task_id=task.id,
        file_path="translations/t1/result.pdf",
        file_size=128,
        pages=3,
        mode="latex",
    )
    db_session.add_all([paper, result])
    await db_session.commit()
    return search.id, task.id, paper.arxiv_id


async def test_history_listing(api_client, db_session: AsyncSession) -> None:
    search_id, task_id, _paper_id = await seed_history(db_session)

    response = await api_client.get("/api/history")
    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["type"] for item in items] == ["translation", "search"]

    translation, search = items
    assert translation["item_id"] == f"translation:{task_id}"
    assert translation["title"] == "My Paper"
    assert translation["status"] == "completed"
    assert translation["updated_at"] is not None
    assert search["item_id"] == f"search:{search_id}"
    assert search["title"] == "query alpha"
    assert search["status"] is None

    limited = await api_client.get("/api/history", params={"limit": 1})
    assert [item["type"] for item in limited.json()["items"]] == ["translation"]


async def test_delete_search_history(api_client, db_session: AsyncSession) -> None:
    search_id, _task_id, paper_id = await seed_history(db_session)

    response = await api_client.delete(f"/api/history/search:{search_id}")
    assert response.status_code == 204
    rows = (await db_session.execute(select(SearchQuery))).scalars().all()
    assert rows == []
    # Paper cache rows are shared and must survive the history deletion.
    assert await db_session.get(Paper, paper_id) is not None


async def test_delete_translation_history(api_client, db_session: AsyncSession) -> None:
    _search_id, task_id, _paper_id = await seed_history(db_session)

    response = await api_client.delete(f"/api/history/translation:{task_id}")
    assert response.status_code == 204
    assert (await db_session.execute(select(TranslationTask))).scalars().all() == []
    assert (await db_session.execute(select(TranslationResult))).scalars().all() == []


async def test_delete_history_unknown_item(api_client, db_session: AsyncSession) -> None:
    await seed_history(db_session)
    assert (await api_client.delete("/api/history/search:no-such-id")).status_code == 404
    assert (await api_client.delete("/api/history/translation:no-such-id")).status_code == 404
    assert (await api_client.delete("/api/history/junk")).status_code == 404


async def test_settings_roundtrip(api_client, db_session: AsyncSession) -> None:
    initial = await api_client.get("/api/settings")
    assert initial.status_code == 200
    assert initial.json() == {
        "settings": {"default_target_language": None, "default_translation_model": None}
    }

    updated = await api_client.put(
        "/api/settings",
        json={"default_target_language": "ru", "default_translation_model": "openai/gpt-4o-mini"},
    )
    assert updated.status_code == 200
    assert updated.json()["settings"]["default_target_language"] == "ru"

    rows = (await db_session.execute(select(UserSettings))).scalars().all()
    assert len(rows) == 1
    assert rows[0].settings["default_translation_model"] == "openai/gpt-4o-mini"

    reread = await api_client.get("/api/settings")
    assert reread.json() == updated.json()

    reset = await api_client.put("/api/settings", json={"default_target_language": None})
    assert reset.json()["settings"]["default_target_language"] is None


async def test_settings_rejects_unknown_language(api_client, db_session: AsyncSession) -> None:
    response = await api_client.put(
        "/api/settings", json={"default_target_language": "xx"}
    )
    assert response.status_code == 400
    assert "Unsupported target language" in response.json()["detail"]
