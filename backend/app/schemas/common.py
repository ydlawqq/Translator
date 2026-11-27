"""API contracts (Pydantic schemas). These are the single source of truth shared by
frontend and backend; see docs/API_CONTRACTS.md for prose + SSE event formats.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

SUPPORTED_LANGUAGES: dict[str, str] = {
    "ru": "Русский",
    "en": "English",
    "de": "Deutsch",
    "fr": "Français",
    "es": "Español",
    "it": "Italiano",
    "pt": "Português",
    "zh": "中文",
    "ja": "日本語",
    "ko": "한국어",
}


class PaperSchema(BaseModel):
    arxiv_id: str = Field(examples=["2401.12345v1"])
    title: str
    authors: list[str] = []
    abstract: str | None = None
    published: datetime | None = None
    updated: datetime | None = None
    categories: list[str] = []
    primary_category: str | None = None
    pdf_url: str = ""
    abs_url: str = ""
    comment: str | None = None
    version: int = 1
    relevance_score: float | None = Field(default=None, description="0..1, heuristic relevance for the query")


class ErrorResponse(BaseModel):
    detail: str


class HealthResponse(BaseModel):
    status: str = "ok"
    app: str = "Translator"
    version: str = "0.1.0"
    research_agent_configured: bool = False
    translation_providers: list[str] = []
    database: bool = False
