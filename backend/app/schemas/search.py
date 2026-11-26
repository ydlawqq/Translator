from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.common import PaperSchema


class SearchFilters(BaseModel):
    categories: list[str] = Field(default_factory=list, examples=[["cs.AI", "cs.CL"]])
    date_from: datetime | None = None
    date_to: datetime | None = None
    authors: list[str] = Field(default_factory=list)
    max_results: int = Field(default=10, ge=1, le=50)
    sort_by: Literal["relevance", "submittedDate"] = "relevance"


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    page: int = Field(default=0, ge=0, description="Page index (offset = page * max_results)")


class SearchResponse(BaseModel):
    search_id: str
    query: str
    filters: SearchFilters
    papers: list[PaperSchema]
    total: int
    page: int
    created_at: datetime
