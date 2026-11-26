"""History endpoints: union of searches and translation tasks. Contract: docs/API_CONTRACTS.md."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.db.models.search import SearchQuery
from app.db.models.translation import TranslationResult, TranslationTask
from app.schemas.history import HistoryItem, HistoryResponse

router = APIRouter(prefix="/api", tags=["history"])
logger = logging.getLogger(__name__)


@router.get("/history", response_model=HistoryResponse)
async def history(
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> HistoryResponse:
    """Recent searches and translation tasks, newest first."""
    searches = (
        await db.execute(select(SearchQuery).order_by(SearchQuery.created_at.desc()).limit(limit))
    ).scalars().all()
    tasks = (
        await db.execute(select(TranslationTask).order_by(TranslationTask.created_at.desc()).limit(limit))
    ).scalars().all()
    items = [
        HistoryItem(
            item_id=f"search:{record.id}",
            type="search",
            title=record.query,
            status=None,
            created_at=record.created_at,
            updated_at=None,
        )
        for record in searches
    ] + [
        HistoryItem(
            item_id=f"translation:{task.id}",
            type="translation",
            title=task.paper_title or task.arxiv_id,
            status=task.status,
            created_at=task.created_at,
            updated_at=task.updated_at,
        )
        for task in tasks
    ]
    items.sort(key=lambda item: item.created_at, reverse=True)
    return HistoryResponse(items=items[:limit])


@router.delete("/history/{item_id}", status_code=204)
async def delete_history(item_id: str, db: AsyncSession = Depends(get_db)) -> None:
    """Delete one history entry (shared Paper cache rows are kept)."""
    kind, _, raw_id = item_id.partition(":")
    if kind == "search":
        record = (
            await db.execute(select(SearchQuery).where(SearchQuery.id == raw_id))
        ).scalar_one_or_none()
        if record is None:
            raise HTTPException(status_code=404, detail=f"History item not found: {item_id}")
        await db.delete(record)
    elif kind == "translation":
        task = (
            await db.execute(select(TranslationTask).where(TranslationTask.id == raw_id))
        ).scalar_one_or_none()
        if task is None:
            raise HTTPException(status_code=404, detail=f"History item not found: {item_id}")
        # The result row belongs to the task; generated files on disk may remain.
        await db.execute(delete(TranslationResult).where(TranslationResult.task_id == task.id))
        await db.delete(task)
    else:
        raise HTTPException(status_code=404, detail=f"History item not found: {item_id}")
    await db.commit()
