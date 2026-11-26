"""ArXiv API client: search, metadata, PDF and LaTeX-source download.

Implements ArxivClientProtocol (app/arxiv/interfaces.py) and registers itself
at import time. Contract notes:

- Official Atom API (http://export.arxiv.org/api/query), parsed with feedparser.
- Every HTTP call is rate-limited (settings.arxiv_request_interval) via a
  module-level asyncio.Lock, time-boxed (settings.arxiv_timeout) and retried
  once on 429/5xx with a small backoff derived from the same interval.
- PDFs and sources are cached through the storage layer under
  papers/<safe_id>/original.pdf and papers/<safe_id>/source.bin.
- Sources are NEVER unpacked here; raw bytes only (parsing is the processing
  module's job, outside a sandbox).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone

import feedparser
import httpx

from app.arxiv.interfaces import register_arxiv_client
from app.core.config import get_settings
from app.core.storage import get_storage
from app.schemas.common import PaperSchema
from app.schemas.search import SearchFilters

logger = logging.getLogger(__name__)

API_URL = "http://export.arxiv.org/api/query"
PDF_URL = "https://arxiv.org/pdf/{arxiv_id}"
EPRINT_URL = "https://arxiv.org/e-print/{arxiv_id}"
USER_AGENT = "Transtalor/0.1 (research tool)"

# New style (2401.12345, optional v2) or old style (hep-th/9901001, math.GT/0309136).
ARXIV_ID_RE = re.compile(
    r"^(?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?$",
    re.IGNORECASE,
)
_VERSION_RE = re.compile(r"v(\d+)$")
_FIELD_PREFIX_RE = re.compile(r"^(all|ti|au|abs|co|jr|cat|id):", re.IGNORECASE)
_TERM_CLEAN_RE = re.compile(r"[^\w\-.]+")

_RETRY_STATUSES = (429, *range(500, 601))


class ArxivError(Exception):
    """arXiv API failure with a user-presentable message."""


def is_valid_arxiv_id(arxiv_id: str) -> bool:
    """True for new-style (2401.12345v2) or old-style (hep-th/9901001) ids."""
    return bool(ARXIV_ID_RE.match(arxiv_id.strip()))


def split_version(arxiv_id: str) -> tuple[str, int]:
    """Split '2401.12345v2' into ('2401.12345', 2); implicit version is 1."""
    match = _VERSION_RE.search(arxiv_id)
    if match:
        return arxiv_id[: match.start()], int(match.group(1))
    return arxiv_id, 1


def _storage_id(arxiv_id: str) -> str:
    """Filesystem-safe cache key (mirrors storage._sanitize_id)."""
    return "".join(c for c in arxiv_id if c.isalnum() or c in "-._")


def build_search_query(query: str, filters: SearchFilters) -> str:
    """Compose the arXiv search_query string from free text and filters.

    Free text becomes ANDed all:<term> clauses unless it already carries an
    arXiv field prefix (ti:, au:, cat:, ...); categories/authors/date range
    are appended as cat:/au:"..."/submittedDate:[... TO ...] clauses.
    """
    clauses: list[str] = []
    text = query.strip()
    if text:
        if _FIELD_PREFIX_RE.match(text):
            clauses.append(text)
        else:
            terms = _TERM_CLEAN_RE.sub(" ", text).split()
            clauses.extend(f"all:{term}" for term in terms)
    clauses.extend(f"cat:{cat.strip()}" for cat in filters.categories if cat.strip())
    clauses.extend(f'au:"{author.strip()}"' for author in filters.authors if author.strip())
    if filters.date_from or filters.date_to:
        start = filters.date_from.strftime("%Y%m%d%H%M") if filters.date_from else "199101010000"
        end = filters.date_to.strftime("%Y%m%d%H%M") if filters.date_to else "209912312359"
        clauses.append(f"submittedDate:[{start} TO {end}]")
    return " AND ".join(clauses)


# --- Global rate limiting (module level: shared by all client instances) ---

_rate_lock = asyncio.Lock()
_last_request_at = 0.0


async def _throttle() -> None:
    """Ensure at least settings.arxiv_request_interval between arXiv requests."""
    global _last_request_at
    interval = get_settings().arxiv_request_interval
    async with _rate_lock:
        wait = interval - (time.monotonic() - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_at = time.monotonic()


class ArxivClient:
    """Async arXiv API client. `transport` is injectable for tests."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    def _http_client(self) -> httpx.AsyncClient:
        settings = get_settings()
        return httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT},
            timeout=httpx.Timeout(settings.arxiv_timeout, connect=15.0),
            follow_redirects=True,
            transport=self._transport,
        )

    async def _fetch(self, url: str, *, params: dict[str, str] | None = None) -> bytes | None:
        """GET url with rate limiting + one retry on 429/5xx.

        Returns response bytes, or None on HTTP 404. Size is capped by
        settings.max_download_size while streaming.
        """
        settings = get_settings()
        async with self._http_client() as client:
            for attempt in (1, 2):
                await _throttle()
                try:
                    async with client.stream("GET", url, params=params) as resp:
                        if resp.status_code == httpx.codes.OK:
                            return await _read_bounded(resp, settings.max_download_size)
                        if resp.status_code == httpx.codes.NOT_FOUND:
                            return None
                        if resp.status_code in _RETRY_STATUSES and attempt == 1:
                            logger.warning("arXiv returned %s for %s; retrying once", resp.status_code, url)
                            await asyncio.sleep(settings.arxiv_request_interval * 2)
                            continue
                        raise ArxivError(f"arXiv returned HTTP {resp.status_code} for {url.split('?')[0]}")
                except httpx.HTTPError as exc:
                    raise ArxivError(f"arXiv request failed: {exc}") from exc
        raise ArxivError(f"arXiv request failed for {url}")

    async def search(self, query: str, filters: SearchFilters, page: int = 0) -> tuple[list[PaperSchema], int]:
        """Search arXiv; returns (papers, total). Raises ArxivError on failure."""
        params = {
            "search_query": build_search_query(query, filters),
            "start": page * filters.max_results,
            "max_results": filters.max_results,
            "sortBy": "submittedDate" if filters.sort_by == "submittedDate" else "relevance",
            "sortOrder": "descending",
        }
        content = await self._fetch(API_URL, params=params)
        if content is None:
            raise ArxivError("arXiv search endpoint is unavailable")
        return parse_atom_feed(content)

    async def get_metadata(self, arxiv_id: str) -> PaperSchema | None:
        """Fetch one paper by id (version stripped); None when not found."""
        if not is_valid_arxiv_id(arxiv_id):
            raise ArxivError(f"Invalid arXiv id: {arxiv_id}")
        base_id, _ = split_version(arxiv_id.strip())
        content = await self._fetch(API_URL, params={"id_list": base_id})
        if content is None:
            return None
        papers, _total = parse_atom_feed(content)
        return papers[0] if papers else None

    async def fetch_pdf(self, arxiv_id: str) -> bytes:
        """Download the original PDF with storage cache. Raises ArxivError."""
        if not is_valid_arxiv_id(arxiv_id):
            raise ArxivError(f"Invalid arXiv id: {arxiv_id}")
        base_id, _ = split_version(arxiv_id.strip())
        parts = ["papers", _storage_id(base_id), "original.pdf"]
        storage = get_storage()
        if storage.exists(parts):
            return storage.read_bytes(parts)
        data = await self._fetch(PDF_URL.format(arxiv_id=base_id))
        if data is None or not data.lstrip()[:5].startswith(b"%PDF"):
            raise ArxivError(f"PDF is not available for {base_id}")
        storage.write_stream(parts, iter([data]))
        logger.info("Cached PDF for %s (%d bytes)", base_id, len(data))
        return data

    async def fetch_source(self, arxiv_id: str) -> bytes | None:
        """Download LaTeX sources (tar.gz / gz / plain tex); None if absent.

        Raw bytes only — never unpacked here. Cached as source.bin.
        """
        if not is_valid_arxiv_id(arxiv_id):
            raise ArxivError(f"Invalid arXiv id: {arxiv_id}")
        base_id, _ = split_version(arxiv_id.strip())
        parts = ["papers", _storage_id(base_id), "source.bin"]
        storage = get_storage()
        if storage.exists(parts):
            return storage.read_bytes(parts)
        data = await self._fetch(EPRINT_URL.format(arxiv_id=base_id))
        if data is None:
            return None
        storage.write(parts, data)
        logger.info("Cached sources for %s (%d bytes)", base_id, len(data))
        return data

    async def has_source(self, arxiv_id: str) -> bool:
        """True when LaTeX sources exist (cached knowledge or HEAD request).

        arXiv redirects /e-print/<id> to /src/<id> for old ids; redirects are
        followed, so the final status decides. Unexpected statuses raise.
        """
        if not is_valid_arxiv_id(arxiv_id):
            raise ArxivError(f"Invalid arXiv id: {arxiv_id}")
        base_id, _ = split_version(arxiv_id.strip())
        parts = ["papers", _storage_id(base_id), "source.bin"]
        if get_storage().exists(parts):
            return True
        url = EPRINT_URL.format(arxiv_id=base_id)
        await _throttle()
        try:
            async with self._http_client() as client:
                resp = await client.head(url)
        except httpx.HTTPError as exc:
            raise ArxivError(f"arXiv request failed: {exc}") from exc
        if resp.status_code == httpx.codes.OK:
            return True
        if resp.status_code == httpx.codes.NOT_FOUND:
            return False
        logger.warning("arXiv HEAD %s returned HTTP %s", url, resp.status_code)
        raise ArxivError(f"arXiv returned HTTP {resp.status_code} for {url.split('?')[0]}")


async def _read_bounded(resp: httpx.Response, limit: int) -> bytes:
    """Read the response body enforcing the download size limit."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in resp.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise ArxivError("Downloaded file exceeds the allowed size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def parse_atom_feed(content: bytes) -> tuple[list[PaperSchema], int]:
    """Parse an arXiv Atom response into (papers, total_results)."""
    parsed = feedparser.parse(content)
    raw_total = parsed.feed.get("opensearch_totalresults")
    try:
        total = int(raw_total)
    except (TypeError, ValueError):
        total = len(parsed.entries)
    papers = [paper for paper in (_entry_to_paper(entry) for entry in parsed.entries) if paper]
    return papers, max(total, len(papers))


def _entry_to_paper(entry) -> PaperSchema | None:  # noqa: ANN001 - feedparser FeedParserDict is untyped
    """Convert one Atom <entry> to PaperSchema; None for unparseable entries."""
    raw_id = str(entry.get("id") or "")
    arxiv_id = raw_id.rsplit("/abs/", 1)[-1]
    if not arxiv_id or not is_valid_arxiv_id(arxiv_id):
        logger.warning("Skipping arXiv entry with unparsable id %r", raw_id)
        return None
    base_id, version = split_version(arxiv_id)
    tags = [str(tag.get("term")) for tag in entry.get("tags", []) if tag.get("term")]
    primary = entry.get("arxiv_primary_category")
    primary_term = primary.get("term") if primary else None
    return PaperSchema(
        arxiv_id=arxiv_id,
        title=re.sub(r"\s+", " ", str(entry.get("title") or "")).strip(),
        authors=[str(author.get("name") or "") for author in entry.get("authors", []) if author.get("name")],
        abstract=(str(entry.get("summary") or "").strip()) or None,
        published=_entry_datetime(entry, "published"),
        updated=_entry_datetime(entry, "updated"),
        categories=tags,
        primary_category=primary_term or (tags[0] if tags else None),
        pdf_url=PDF_URL.format(arxiv_id=arxiv_id),
        abs_url=f"https://arxiv.org/abs/{base_id}",
        comment=(str(entry.get("arxiv_comment")).strip() or None) if entry.get("arxiv_comment") else None,
        version=version,
    )


def _entry_datetime(entry, key: str) -> datetime | None:  # noqa: ANN001 - feedparser entry is untyped
    """Parse an Atom timestamp (prefers feedparser's struct_time)."""
    parsed = entry.get(f"{key}_parsed")
    if parsed:
        return datetime(*parsed[:6], tzinfo=timezone.utc)
    raw = entry.get(key)
    if not raw:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(str(raw), fmt)
        except ValueError:
            continue
    logger.warning("Unparsable arXiv timestamp %r for %s", raw, key)
    return None


register_arxiv_client(ArxivClient())
