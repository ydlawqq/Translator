"""Direct arXiv search endpoints (no LLM). Contract: docs/API_CONTRACTS.md."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.arxiv import interfaces
from app.arxiv.client import ArxivError
from app.db.models.search import Paper, SearchQuery
from app.research_agent.ranking import score_relevance
from app.research_agent.tools import upsert_paper_cache
from app.schemas.common import PaperSchema
from app.schemas.search import SearchFilters, SearchRequest, SearchResponse

router = APIRouter(prefix="/api", tags=["search"])
logger = logging.getLogger(__name__)

# Reserved keys inside the SearchQuery.filters JSON column: the Paper cache is
# shared across searches, so the ordered result ids (and the requested page)
# are stored alongside the filters to allow exact reconstruction by id.
_PAPER_IDS_KEY = "_paper_ids"
_PAGE_KEY = "_page"


@router.post("/search", response_model=SearchResponse)
async def search(body: SearchRequest, db: AsyncSession = Depends(get_db)) -> SearchResponse:
    """Run a direct arXiv search, rank results heuristically and record it."""
    try:
        papers, total = await interfaces.get_arxiv_client().search(body.query, body.filters, body.page)
    except ArxivError as exc:
        logger.warning("Search failed for %r: %s", body.query, exc)
        raise HTTPException(status_code=502, detail=f"arXiv search failed: {exc}") from exc

    for paper in papers:
        paper.relevance_score = score_relevance(body.query, paper)
    papers.sort(key=lambda paper: paper.relevance_score or 0.0, reverse=True)

    record = SearchQuery(
        query=body.query,
        filters=_filters_payload(body.filters, papers, body.page),
        total_results=total,
    )
    db.add(record)
    await upsert_paper_cache(db, papers)
    await db.commit()
    return SearchResponse(
        search_id=record.id,
        query=body.query,
        filters=body.filters,
        papers=papers,
        total=total,
        page=body.page,
        created_at=record.created_at,
    )


@router.get("/search/{search_id}", response_model=SearchResponse)
async def get_search(search_id: str, db: AsyncSession = Depends(get_db)) -> SearchResponse:
    """Reconstruct a recorded search from the Paper cache (no arXiv calls)."""
    record = (
        await db.execute(select(SearchQuery).where(SearchQuery.id == search_id))
    ).scalar_one_or_none()
    if record is None:
        raise HTTPException(status_code=404, detail=f"Search not found: {search_id}")

    stored = dict(record.filters or {})
    paper_ids = [str(pid) for pid in stored.pop(_PAPER_IDS_KEY, [])]
    page = int(stored.pop(_PAGE_KEY, 0) or 0)
    filters = SearchFilters(**stored)
    rows = (
        await db.execute(select(Paper).where(Paper.arxiv_id.in_(paper_ids)))
    ).scalars().all()
    by_id = {row.arxiv_id: row for row in rows}
    papers = [_paper_from_cache(by_id[arxiv_id]) for arxiv_id in paper_ids if arxiv_id in by_id]
    return SearchResponse(
        search_id=record.id,
        query=record.query,
        filters=filters,
        papers=papers,
        total=record.total_results,
        page=page,
        created_at=record.created_at,
    )


def _filters_payload(filters: SearchFilters, papers: list[PaperSchema], page: int) -> dict:
    payload = filters.model_dump(mode="json")
    payload[_PAPER_IDS_KEY] = [paper.arxiv_id for paper in papers]
    payload[_PAGE_KEY] = page
    return payload


def _paper_from_cache(row: Paper) -> PaperSchema:
    return PaperSchema(
        arxiv_id=row.arxiv_id,
        title=row.title,
        authors=row.authors or [],
        abstract=row.abstract,
        published=row.published,
        updated=row.updated,
        categories=row.categories or [],
        primary_category=row.primary_category,
        pdf_url=row.pdf_url,
        abs_url=row.abs_url,
        comment=row.comment,
        version=row.version,
        relevance_score=row.relevance_score,
    )
