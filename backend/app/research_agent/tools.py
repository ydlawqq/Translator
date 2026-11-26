"""Research Agent tools: OpenAI function schemas + implementations.

Tools wrap the arXiv client and never call the LLM (the main model already
sees tool results; summarize_paper just returns metadata + full abstract).
Each tool returns a ToolOutcome: a JSON string for the LLM conversation plus
structured data the agent loop turns into SSE `results` events.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.arxiv.client import ArxivError
from app.arxiv.interfaces import ArxivClientProtocol
from app.db.models.search import Paper, SearchQuery
from app.research_agent.ranking import score_relevance
from app.schemas.common import PaperSchema
from app.schemas.search import SearchFilters

logger = logging.getLogger(__name__)

ABSTRACT_TOOL_LIMIT = 700  # chars shown to the LLM per search hit
DEFAULT_TOOL_MAX_RESULTS = 10


@dataclass
class ToolOutcome:
    """Result of one tool execution."""

    llm_content: str  # JSON string appended as the tool role message
    papers: list[PaperSchema] = field(default_factory=list)  # non-empty -> results SSE event
    query: str = ""
    total: int = 0


TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "search_arxiv",
            "description": (
                "Поиск публикаций на arXiv. ВСЕГДА используй этот инструмент, "
                "когда пользователь ищет статьи."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Поисковый запрос: ключевые слова или arXiv-синтаксис "
                            "(ti:, au:, cat:, abs:)."
                        ),
                    },
                    "categories": {"type": "array", "items": {"type": "string"}, "description": "arXiv категории (cs.AI, ...)"},
                    "date_from": {"type": "string", "description": "Дата публикации 'с', ISO 8601 (2024-01-01)"},
                    "date_to": {"type": "string", "description": "Дата публикации 'по', ISO 8601"},
                    "authors": {"type": "array", "items": {"type": "string"}},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
                    "sort_by": {"type": "string", "enum": ["relevance", "submittedDate"]},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_paper_metadata",
            "description": "Метаданные конкретной статьи по arXiv ID.",
            "parameters": {
                "type": "object",
                "properties": {"arxiv_id": {"type": "string"}},
                "required": ["arxiv_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_paper_pdf",
            "description": "Ссылки на PDF статьи (URL на arXiv и endpoint скачивания). Не скачивает файл.",
            "parameters": {
                "type": "object",
                "properties": {"arxiv_id": {"type": "string"}},
                "required": ["arxiv_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_paper_source",
            "description": "Проверка доступности LaTeX-исходников статьи.",
            "parameters": {
                "type": "object",
                "properties": {"arxiv_id": {"type": "string"}},
                "required": ["arxiv_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "summarize_paper",
            "description": "Метаданные статьи и полный abstract — для краткого пересказа.",
            "parameters": {
                "type": "object",
                "properties": {"arxiv_id": {"type": "string"}},
                "required": ["arxiv_id"],
            },
        },
    },
]


async def execute_tool(name: str, arguments: str, client: ArxivClientProtocol, db: AsyncSession) -> ToolOutcome:
    """Dispatch one LLM tool call; failures become JSON errors the model can recover from."""
    impl = _IMPLEMENTATIONS.get(name)
    if impl is None:
        return ToolOutcome(llm_content=json.dumps({"error": f"Неизвестный инструмент: {name}"}, ensure_ascii=False))
    try:
        args = json.loads(arguments) if arguments.strip() else {}
        if not isinstance(args, dict):
            raise ValueError("аргументы должны быть JSON-объектом")
    except (json.JSONDecodeError, ValueError) as exc:
        return ToolOutcome(llm_content=json.dumps({"error": f"Некорректные аргументы: {exc}"}, ensure_ascii=False))
    try:
        return await impl(client, db, args)
    except (ArxivError, ValueError, TypeError) as exc:
        logger.info("Tool %s failed: %s", name, exc)
        return ToolOutcome(llm_content=json.dumps({"error": f"Ошибка инструмента: {exc}"}, ensure_ascii=False))


async def tool_search_arxiv(client: ArxivClientProtocol, db: AsyncSession, args: dict) -> ToolOutcome:
    """Search arXiv, rank heuristically, persist SearchQuery + Paper cache."""
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("параметр 'query' обязателен")
    sort_by = args.get("sort_by")
    filters = SearchFilters(
        categories=[str(c) for c in args.get("categories") or []],
        date_from=_parse_date(args.get("date_from")),
        date_to=_parse_date(args.get("date_to")),
        authors=[str(a) for a in args.get("authors") or []],
        max_results=_clamp_int(args.get("max_results"), 1, 50, DEFAULT_TOOL_MAX_RESULTS),
        sort_by=sort_by if sort_by in ("relevance", "submittedDate") else "relevance",
    )
    papers, total = await client.search(query, filters)
    for paper in papers:
        paper.relevance_score = score_relevance(query, paper)
    papers.sort(key=lambda p: p.relevance_score or 0.0, reverse=True)
    stored_filters = filters.model_dump(mode="json")
    stored_filters["_paper_ids"] = [p.arxiv_id for p in papers]
    record = SearchQuery(query=query, filters=stored_filters, total_results=total)
    db.add(record)
    await upsert_paper_cache(db, papers)
    await db.commit()
    compact = [_compact_paper(p) for p in papers]
    return ToolOutcome(
        llm_content=json.dumps(
            {"query": query, "total": total, "search_id": record.id, "papers": compact},
            ensure_ascii=False,
            default=str,
        ),
        papers=papers,
        query=query,
        total=total,
    )


async def tool_get_paper_metadata(client: ArxivClientProtocol, db: AsyncSession, args: dict) -> ToolOutcome:
    """Metadata for one arXiv id (cached into the papers table)."""
    arxiv_id = _require_id(args)
    paper = await client.get_metadata(arxiv_id)
    if paper is None:
        return ToolOutcome(llm_content=json.dumps({"error": f"Статья не найдена: {arxiv_id}"}, ensure_ascii=False))
    await upsert_paper_cache(db, [paper])
    await db.commit()
    return ToolOutcome(llm_content=json.dumps(paper.model_dump(mode="json"), ensure_ascii=False, default=str))


async def tool_get_paper_pdf(client: ArxivClientProtocol, db: AsyncSession, args: dict) -> ToolOutcome:
    """PDF links only — bytes are never inlined into the chat."""
    arxiv_id = _require_id(args)
    payload = {
        "arxiv_id": arxiv_id,
        "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}",
        "download_url": f"/api/papers/{arxiv_id}/pdf",
    }
    return ToolOutcome(llm_content=json.dumps(payload, ensure_ascii=False))


async def tool_get_paper_source(client: ArxivClientProtocol, db: AsyncSession, args: dict) -> ToolOutcome:
    """LaTeX sources availability check."""
    arxiv_id = _require_id(args)
    available = await client.has_source(arxiv_id)
    return ToolOutcome(llm_content=json.dumps({"arxiv_id": arxiv_id, "available": available}, ensure_ascii=False))


async def tool_summarize_paper(client: ArxivClientProtocol, db: AsyncSession, args: dict) -> ToolOutcome:
    """Metadata + full abstract; the main model composes the summary itself."""
    arxiv_id = _require_id(args)
    paper = await client.get_metadata(arxiv_id)
    if paper is None:
        return ToolOutcome(llm_content=json.dumps({"error": f"Статья не найдена: {arxiv_id}"}, ensure_ascii=False))
    await upsert_paper_cache(db, [paper])
    await db.commit()
    payload = paper.model_dump(mode="json")
    payload["summary_hint"] = "Составь краткое резюме по этим метаданным и abstract."
    return ToolOutcome(llm_content=json.dumps(payload, ensure_ascii=False, default=str))


async def upsert_paper_cache(db: AsyncSession, papers: Sequence[PaperSchema]) -> None:
    """Insert-or-update Paper cache rows; newest metadata wins.

    Shared by the agent tools and the direct /api/search route. Documents are
    never stored here — only metadata (files live in the storage layer).
    """
    if not papers:
        return
    rows = (
        await db.execute(select(Paper).where(Paper.arxiv_id.in_([p.arxiv_id for p in papers])))
    ).scalars().all()
    by_id = {row.arxiv_id: row for row in rows}
    for paper in papers:
        row = by_id.get(paper.arxiv_id)
        if row is None:
            db.add(Paper(arxiv_id=paper.arxiv_id, **_paper_columns(paper)))
        else:
            for key, value in _paper_columns(paper).items():
                setattr(row, key, value)


def _paper_columns(paper: PaperSchema) -> dict:
    return {
        "title": paper.title,
        "authors": paper.authors,
        "abstract": paper.abstract,
        "published": paper.published,
        "updated": paper.updated,
        "categories": paper.categories,
        "primary_category": paper.primary_category,
        "pdf_url": paper.pdf_url,
        "abs_url": paper.abs_url,
        "comment": paper.comment,
        "version": paper.version,
        "relevance_score": paper.relevance_score,
    }


def _compact_paper(paper: PaperSchema) -> dict:
    """Compact result representation for the LLM context window."""
    return {
        "id": paper.arxiv_id,
        "title": paper.title,
        "authors": paper.authors[:8],
        "published": paper.published.isoformat() if paper.published else None,
        "categories": paper.categories[:6],
        "relevance_score": paper.relevance_score,
        "abstract": (paper.abstract or "")[:ABSTRACT_TOOL_LIMIT],
    }


def _require_id(args: dict) -> str:
    arxiv_id = str(args.get("arxiv_id") or "").strip()
    if not arxiv_id:
        raise ValueError("параметр 'arxiv_id' обязателен")
    return arxiv_id


def _parse_date(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(f"дата должна быть строкой, получено {type(value).__name__}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"некорректная дата: {value}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _clamp_int(value: object, low: int, high: int, default: int) -> int:
    if value is None:
        return default
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"ожидалось целое число, получено {value!r}") from exc
    return max(low, min(high, number))


_IMPLEMENTATIONS = {
    "search_arxiv": tool_search_arxiv,
    "get_paper_metadata": tool_get_paper_metadata,
    "get_paper_pdf": tool_get_paper_pdf,
    "get_paper_source": tool_get_paper_source,
    "summarize_paper": tool_summarize_paper,
}
