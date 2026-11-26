"""Unit tests for the arXiv client. All HTTP is mocked via httpx.MockTransport."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Callable

import httpx
import pytest

from app.arxiv.client import (
    ArxivClient,
    ArxivError,
    build_search_query,
    is_valid_arxiv_id,
    split_version,
)
from app.core.config import get_settings
from app.schemas.search import SearchFilters

ATOM_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <id>http://arxiv.org/api/query</id>
  <title type="html">ArXiv Query</title>
  <updated>2024-02-01T00:00:00Z</updated>
  <opensearch:totalResults>42</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
  <opensearch:itemsPerPage>10</opensearch:itemsPerPage>
  <entry>
    <id>http://arxiv.org/abs/2401.12345v2</id>
    <updated>2024-01-20T18:00:00Z</updated>
    <published>2024-01-15T12:30:00Z</published>
    <title>
      Medical Transformers:
      A Survey
    </title>
    <summary>  We survey transformers in medicine.  </summary>
    <author><name>Alice Author</name></author>
    <author><name>Bob Builder</name></author>
    <arxiv:comment>15 pages, 4 figures</arxiv:comment>
    <arxiv:primary_category term="cs.CV"/>
    <category term="cs.CV"/>
    <category term="cs.AI"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/hep-th/9901001v1</id>
    <updated>1999-01-05T00:00:00Z</updated>
    <published>1999-01-02T00:00:00Z</published>
    <title>Old-style paper</title>
    <summary>Matrix models.</summary>
    <author><name>Carol Old</name></author>
    <category term="hep-th"/>
  </entry>
</feed>
"""

EMPTY_FEED = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<feed xmlns="http://www.w3.org/2005/Atom">'
    "<id>http://arxiv.org/api/query</id><title>ArXiv Query</title>"
    "<updated>2024-02-01T00:00:00Z</updated>"
    "<opensearch:totalResults xmlns:opensearch=\"http://a9.com/-/spec/opensearch/1.1/\">0</opensearch:totalResults>"
    "</feed>"
)

PDF_BYTES = b"%PDF-1.4 minimal pdf"


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> ArxivClient:
    return ArxivClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def fast_settings(monkeypatch, tmp_path):
    """Deterministic settings: no rate-limit delay, tmp storage root."""
    settings = get_settings()
    monkeypatch.setattr(settings, "arxiv_request_interval", 0.0)
    monkeypatch.setattr(settings, "arxiv_timeout", 5.0)
    monkeypatch.setattr(settings, "storage_path", tmp_path)
    return settings


def feed_handler(calls: list[httpx.Request]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200, content=ATOM_FEED.encode(), headers={"content-type": "application/atom+xml"}
        )

    return handler


async def test_search_composes_query_params(fast_settings) -> None:
    calls: list[httpx.Request] = []
    client = make_client(feed_handler(calls))
    filters = SearchFilters(
        categories=["cs.CV", "cs.AI"],
        date_from=datetime(2024, 1, 1, tzinfo=timezone.utc),
        date_to=datetime(2024, 6, 1, tzinfo=timezone.utc),
        authors=["Alice"],
        max_results=5,
        sort_by="submittedDate",
    )
    papers, total = await client.search("transformer medical imaging", filters, page=0)

    assert calls[0].url.host == "export.arxiv.org"
    assert calls[0].url.path == "/api/query"
    params = calls[0].url.params
    q = params["search_query"]
    assert "all:transformer" in q and "all:medical" in q and "all:imaging" in q
    assert "cat:cs.CV" in q and "cat:cs.AI" in q
    assert 'au:"Alice"' in q
    assert "submittedDate:[202401010000 TO 202406010000]" in q
    assert params["start"] == "0"
    assert params["max_results"] == "5"
    assert params["sortBy"] == "submittedDate"
    assert params["sortOrder"] == "descending"
    # Spaces must be URL-encoded in the raw request URL (httpx uses '+').
    raw_url = str(calls[0].url)
    assert " " not in raw_url and "+AND+" in raw_url
    assert total == 42
    assert len(papers) == 2


async def test_search_pagination_offset(fast_settings) -> None:
    calls: list[httpx.Request] = []
    client = make_client(feed_handler(calls))
    await client.search("transformers", SearchFilters(max_results=5), page=3)
    assert calls[0].url.params["start"] == "15"


async def test_atom_parsing(fast_settings) -> None:
    client = make_client(feed_handler([]))
    papers, _total = await client.search("anything", SearchFilters())
    new_style = papers[0]
    assert new_style.arxiv_id == "2401.12345v2"
    assert new_style.version == 2
    assert new_style.title == "Medical Transformers: A Survey"
    assert new_style.authors == ["Alice Author", "Bob Builder"]
    assert new_style.abstract == "We survey transformers in medicine."
    assert new_style.published == datetime(2024, 1, 15, 12, 30, tzinfo=timezone.utc)
    assert new_style.updated == datetime(2024, 1, 20, 18, 0, tzinfo=timezone.utc)
    assert new_style.categories == ["cs.CV", "cs.AI"]
    assert new_style.primary_category == "cs.CV"
    assert new_style.comment == "15 pages, 4 figures"
    assert new_style.pdf_url == "https://arxiv.org/pdf/2401.12345v2"
    assert new_style.abs_url == "https://arxiv.org/abs/2401.12345"
    old_style = papers[1]
    assert old_style.arxiv_id == "hep-th/9901001v1"
    assert old_style.version == 1
    assert old_style.primary_category == "hep-th"


async def test_search_field_prefix_passthrough(fast_settings) -> None:
    assert build_search_query("ti:attention", SearchFilters()) == "ti:attention"


async def test_get_metadata_strips_version(fast_settings) -> None:
    calls: list[httpx.Request] = []
    client = make_client(feed_handler(calls))
    paper = await client.get_metadata("2401.12345v1")
    assert calls[0].url.params["id_list"] == "2401.12345"
    assert paper is not None and paper.arxiv_id == "2401.12345v2"


async def test_get_metadata_not_found(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=EMPTY_FEED.encode())

    client = make_client(handler)
    assert await client.get_metadata("2401.99999") is None


async def test_fetch_pdf_and_cache(fast_settings) -> None:
    served = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        served["count"] += 1
        return httpx.Response(200, content=PDF_BYTES, headers={"content-type": "application/pdf"})

    client = make_client(handler)
    first = await client.fetch_pdf("2401.12345v2")
    assert first == PDF_BYTES
    assert served["count"] == 1
    cached = await client.fetch_pdf("2401.12345")  # different suffix, same base id
    assert cached == PDF_BYTES
    assert served["count"] == 1  # second call served from storage cache


async def test_fetch_pdf_rejects_non_pdf(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>no pdf</html>")

    client = make_client(handler)
    with pytest.raises(ArxivError, match="PDF is not available"):
        await client.fetch_pdf("2401.12345")


async def test_fetch_pdf_enforces_size_limit(fast_settings, monkeypatch) -> None:
    monkeypatch.setattr(fast_settings, "max_download_size", 4)
    client = make_client(lambda request: httpx.Response(200, content=PDF_BYTES))
    with pytest.raises(ArxivError, match="size limit"):
        await client.fetch_pdf("2401.12345")


async def test_fetch_source_404_returns_none(fast_settings) -> None:
    served = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        served["count"] += 1
        if request.url.path.endswith("e-print/2401.12345"):
            return httpx.Response(404)
        return httpx.Response(404)

    client = make_client(handler)
    assert await client.fetch_source("2401.12345") is None
    assert served["count"] == 1


async def test_fetch_source_and_cache(fast_settings) -> None:
    served = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        served["count"] += 1
        return httpx.Response(200, content=b"fake-tar-gz-bytes")

    client = make_client(handler)
    data = await client.fetch_source("hep-th/9901001")
    assert data == b"fake-tar-gz-bytes"
    assert await client.fetch_source("hep-th/9901001v2") == b"fake-tar-gz-bytes"
    assert served["count"] == 1  # cached after the first call


async def test_has_source_head_lookup(fast_settings) -> None:
    heads: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            heads.append(request)
            if request.url.path.endswith("2401.99999"):
                return httpx.Response(404)
            return httpx.Response(200)
        return httpx.Response(200, content=b"tex")

    client = make_client(handler)
    assert await client.has_source("2401.12345") is True
    assert await client.has_source("2401.99999") is False
    await client.fetch_source("2401.44444")
    assert await client.has_source("2401.44444") is True
    assert len(heads) == 2  # cached source skips the HEAD request


async def test_has_source_follows_src_redirect(fast_settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/e-print/"):
            return httpx.Response(
                301, headers={"Location": "https://arxiv.org/src/hep-th/9901001"}
            )
        return httpx.Response(200)

    client = make_client(handler)
    assert await client.has_source("hep-th/9901001") is True


async def test_retry_once_on_5xx(fast_settings) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=ATOM_FEED.encode())

    client = make_client(handler)
    papers, _total = await client.search("transformers", SearchFilters())
    assert len(calls) == 2
    assert papers


async def test_persistent_5xx_raises(fast_settings) -> None:
    calls: list[httpx.Request] = []
    client = make_client(
        lambda request: (calls.append(request), httpx.Response(500))[1]
    )
    with pytest.raises(ArxivError, match="HTTP 500"):
        await client.search("transformers", SearchFilters())
    assert len(calls) == 2  # exactly one retry


async def test_rate_limiting_serializes_requests(fast_settings, monkeypatch) -> None:
    monkeypatch.setattr(fast_settings, "arxiv_request_interval", 0.05)
    stamps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        stamps.append(time.monotonic())
        return httpx.Response(200, content=ATOM_FEED.encode())

    client = make_client(handler)
    await asyncio.gather(
        client.search("first", SearchFilters()),
        client.search("second", SearchFilters()),
    )
    assert len(stamps) == 2
    stamps.sort()
    # Throttling is enforced by a lock; ordering serialized, spacing >= interval.
    assert stamps[1] - stamps[0] >= 0.05 * 0.8


async def test_invalid_id_raises(fast_settings) -> None:
    client = make_client(lambda request: httpx.Response(500))
    for bad in ("../etc/passwd", "bad id!", "2401.123"):
        with pytest.raises(ArxivError, match="Invalid arXiv id"):
            await client.get_metadata(bad)


def test_id_helpers() -> None:
    assert split_version("2401.12345v3") == ("2401.12345", 3)
    assert split_version("2401.12345") == ("2401.12345", 1)
    assert is_valid_arxiv_id("2401.12345v2")
    assert is_valid_arxiv_id("2401.12345")
    assert is_valid_arxiv_id("hep-th/9901001")
    assert is_valid_arxiv_id("math.GT/0309136")
    assert not is_valid_arxiv_id("")
    assert not is_valid_arxiv_id("../../etc/passwd")
    assert not is_valid_arxiv_id("2401.12345v")
