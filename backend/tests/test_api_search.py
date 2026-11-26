"""API tests for /api/search and /api/papers with a stubbed arXiv client."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.arxiv import interfaces as arxiv_interfaces
from app.arxiv.client import ArxivError
from app.db.models.search import Paper, SearchQuery
from app.schemas.common import PaperSchema

PDF_BYTES = b"%PDF-1.4 fake pdf body"


def make_paper(index: int, title: str) -> PaperSchema:
    arxiv_id = f"2401.0000{index}v1"
    return PaperSchema(
        arxiv_id=arxiv_id,
        title=title,
        authors=["Alice Author"],
        abstract="We study the topic in depth.",
        published=datetime(2024, 1, index, tzinfo=timezone.utc),
        categories=["cs.AI"],
        primary_category="cs.AI",
        pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
        abs_url=f"https://arxiv.org/abs/{arxiv_id}",
        version=1,
    )


class StubArxiv:
    """ArxivClientProtocol stub with configurable metadata/PDF behavior."""

    def __init__(self, papers: list[PaperSchema], total: int = 42) -> None:
        self.papers = papers
        self.total = total
        self.metadata: PaperSchema | None = None
        self.pdf_bytes: bytes | None = PDF_BYTES
        self.has_source_flag = False

    async def search(self, query, filters, page=0):
        return list(self.papers), self.total

    async def get_metadata(self, arxiv_id):
        return self.metadata

    async def fetch_pdf(self, arxiv_id):
        if self.pdf_bytes is None:
            raise ArxivError("PDF is not available")
        return self.pdf_bytes

    async def fetch_source(self, arxiv_id):
        return b"tex"

    async def has_source(self, arxiv_id):
        return self.has_source_flag


@pytest.fixture
def stub_arxiv(monkeypatch) -> StubArxiv:
    stub = StubArxiv(
        [
            make_paper(1, "LLM agents survey"),
            make_paper(2, "Quantum computing basics"),
        ]
    )
    monkeypatch.setattr(arxiv_interfaces, "get_arxiv_client", lambda: stub)
    return stub


async def test_direct_search_persists_and_ranks(
    api_client, db_session: AsyncSession, stub_arxiv
) -> None:
    response = await api_client.post(
        "/api/search",
        json={
            "query": "LLM agents",
            "filters": {"categories": ["cs.AI"], "max_results": 5},
            "page": 0,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["query"] == "LLM agents"
    assert payload["total"] == 42
    assert payload["page"] == 0
    assert payload["filters"]["categories"] == ["cs.AI"]
    assert len(payload["papers"]) == 2
    scores = [paper["relevance_score"] for paper in payload["papers"]]
    assert all(0.0 <= score <= 1.0 for score in scores)
    assert scores == sorted(scores, reverse=True)
    # The LLM-agents paper must outrank the unrelated one.
    assert payload["papers"][0]["title"] == "LLM agents survey"
    assert payload["papers"][0]["arxiv_id"] == "2401.00001v1"

    search_id = payload["search_id"]
    rows = (await db_session.execute(select(SearchQuery))).scalars().all()
    assert len(rows) == 1 and rows[0].id == search_id and rows[0].total_results == 42
    paper_rows = (await db_session.execute(select(Paper))).scalars().all()
    assert {row.arxiv_id for row in paper_rows} == {"2401.00001v1", "2401.00002v1"}
    return search_id


async def test_get_search_reconstructs_from_cache(
    api_client, db_session: AsyncSession, stub_arxiv
) -> None:
    created = await api_client.post("/api/search", json={"query": "LLM agents"})
    assert created.status_code == 200
    search_id = created.json()["search_id"]

    fetched = await api_client.get(f"/api/search/{search_id}")
    assert fetched.status_code == 200
    payload = fetched.json()
    assert payload["search_id"] == search_id
    assert payload["query"] == "LLM agents"
    assert [paper["arxiv_id"] for paper in payload["papers"]] == [
        "2401.00001v1",
        "2401.00002v1",
    ]
    assert payload["papers"][0]["relevance_score"] is not None

    missing = await api_client.get("/api/search/00000000-0000-4000-8000-ffffffffffff")
    assert missing.status_code == 404


async def test_search_rejects_invalid_filters(api_client, stub_arxiv) -> None:
    response = await api_client.post(
        "/api/search", json={"query": "x", "filters": {"max_results": 100}}
    )
    assert response.status_code == 422


async def test_get_paper_metadata_caches(api_client, db_session, stub_arxiv) -> None:
    stub_arxiv.metadata = make_paper(3, "Metadata paper")
    stub_arxiv.has_source_flag = False
    response = await api_client.get("/api/papers/2401.12345")
    assert response.status_code == 200
    payload = response.json()
    assert payload["arxiv_id"] == "2401.00003v1"
    assert payload["has_source"] is False
    row = await db_session.get(Paper, "2401.00003v1")
    assert row is not None and row.title == "Metadata paper"

    stub_arxiv.metadata = None
    missing = await api_client.get("/api/papers/9999.99999")
    assert missing.status_code == 404


async def test_get_paper_invalid_id(api_client, stub_arxiv) -> None:
    response = await api_client.get("/api/papers/bad_id%21")
    assert response.status_code == 400


async def test_get_paper_pdf_streams(api_client, stub_arxiv) -> None:
    response = await api_client.get("/api/papers/2401.12345v2/pdf")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert "inline" in response.headers["content-disposition"]
    assert "paper-2401.12345.pdf" in response.headers["content-disposition"]
    assert response.content == PDF_BYTES


async def test_get_paper_pdf_upstream_error(api_client, stub_arxiv) -> None:
    stub_arxiv.pdf_bytes = None
    response = await api_client.get("/api/papers/2401.12345/pdf")
    assert response.status_code == 502
    assert "detail" in json.loads(response.content)


async def test_get_paper_pdf_invalid_id(api_client, stub_arxiv) -> None:
    response = await api_client.get("/api/papers/..%2Fsecret/pdf")
    assert response.status_code in (400, 404)
