"""ArXiv client contract. The implementation lives in app/arxiv/client.py
(Backend & Research Agent subagent). The Translation Engine consumes it through
this protocol, so neither module depends on the other's internals.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.schemas.search import SearchFilters


@runtime_checkable
class ArxivClientProtocol(Protocol):
    async def search(
        self, query: str, filters: SearchFilters, page: int = 0
    ) -> tuple[list, int]:
        """Return (papers: list[PaperSchema], total). Raises ArxivError on failure."""
        ...

    async def get_metadata(self, arxiv_id: str):
        """Return PaperSchema | None (None when the paper is not found)."""
        ...

    async def fetch_pdf(self, arxiv_id: str) -> bytes:
        """Download the original PDF (with storage cache). Raises ArxivError."""
        ...

    async def fetch_source(self, arxiv_id: str) -> bytes | None:
        """Download LaTeX sources archive (tar.gz / gz / plain .tex).
        Returns None when sources are not available."""
        ...

    async def has_source(self, arxiv_id: str) -> bool:
        """Check e-print availability (HEAD request or cached knowledge)."""
        ...


_impl = None


def register_arxiv_client(client) -> None:
    global _impl
    _impl = client


def get_arxiv_client():
    if _impl is None:
        # Import triggers registration by the implementing module.
        import app.arxiv.client as _client_module  # noqa: F401
    if _impl is None:
        raise RuntimeError("ArXiv client is not registered")
    return _impl
