from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.common import PaperSchema
from app.schemas.search import SearchFilters


class PaperResponse(PaperSchema):
    has_source: bool | None = None  # LaTeX sources availability (unknown until fetched)
