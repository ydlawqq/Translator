from __future__ import annotations

import logging

from fastapi import APIRouter
from sqlalchemy import text

from app.api.deps import get_db
from app.core.config import get_settings
from app.schemas.common import HealthResponse

router = APIRouter(tags=["system"])
logger = logging.getLogger(__name__)


@router.get("/api/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    settings = get_settings()
    db_ok = False
    try:
        from app.db.base import engine

        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        logger.warning("Health check DB failure: %s", exc)
    providers = [p.id for p in settings.translation_provider_configs()]
    return HealthResponse(
        status="ok" if db_ok else "degraded",
        research_agent_configured=settings.research_llm.is_configured,
        translation_providers=providers,
        database=db_ok,
    )
