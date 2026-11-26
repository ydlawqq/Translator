"""Paper metadata and original-PDF proxy endpoints. Contract: docs/API_CONTRACTS.md."""
from __future__ import annotations

import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.arxiv import interfaces
from app.arxiv.client import ArxivError, is_valid_arxiv_id
from app.research_agent.tools import upsert_paper_cache
from app.schemas.papers import PaperResponse

router = APIRouter(prefix="/api", tags=["papers"])
logger = logging.getLogger(__name__)

_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]")


def _validate_id(arxiv_id: str) -> str:
    arxiv_id = arxiv_id.strip()
    if not is_valid_arxiv_id(arxiv_id):
        # Rejects anything that could be abused for path traversal.
        raise HTTPException(status_code=400, detail=f"Invalid arXiv id: {arxiv_id}")
    return arxiv_id


@router.get("/papers/{arxiv_id}", response_model=PaperResponse)
async def get_paper(arxiv_id: str, db: AsyncSession = Depends(get_db)) -> PaperResponse:
    """Fetch (and cache) paper metadata; has_source when cheaply known."""
    arxiv_id = _validate_id(arxiv_id)
    try:
        paper = await interfaces.get_arxiv_client().get_metadata(arxiv_id)
    except ArxivError as exc:
        logger.warning("Metadata fetch failed for %s: %s", arxiv_id, exc)
        raise HTTPException(status_code=502, detail=f"arXiv metadata fetch failed: {exc}") from exc
    if paper is None:
        raise HTTPException(status_code=404, detail=f"Paper not found: {arxiv_id}")

    await upsert_paper_cache(db, [paper])
    await db.commit()
    try:
        has_source: bool | None = await interfaces.get_arxiv_client().has_source(paper.arxiv_id)
    except ArxivError as exc:
        logger.info("has_source check failed for %s: %s", arxiv_id, exc)
        has_source = None
    return PaperResponse(**paper.model_dump(), has_source=has_source)


@router.get("/papers/{arxiv_id}/pdf")
async def get_paper_pdf(arxiv_id: str) -> Response:
    """Stream the original PDF (cached in storage after first download)."""
    arxiv_id = _validate_id(arxiv_id)
    try:
        data = await interfaces.get_arxiv_client().fetch_pdf(arxiv_id)
    except ArxivError as exc:
        logger.warning("PDF fetch failed for %s: %s", arxiv_id, exc)
        raise HTTPException(status_code=502, detail=f"Failed to fetch PDF from arXiv: {exc}") from exc
    filename = _FILENAME_SAFE_RE.sub("_", arxiv_id.split("v")[0])
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="paper-{filename}.pdf"'},
    )
