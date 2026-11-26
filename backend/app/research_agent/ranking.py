"""Heuristic relevance ranking for arXiv results (no LLM involved).

Used by the search_arxiv agent tool and by POST /api/search: a pure 0..1
score combining token overlap (title weighted higher than abstract) with a
small recency bonus.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.schemas.common import PaperSchema

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_MIN_TOKEN_LEN = 2
_TITLE_WEIGHT = 0.6
_ABSTRACT_WEIGHT = 0.4
_RECENCY_BONUS_MAX = 0.1
_RECENCY_DECAY_YEARS = 5.0


def _tokens(text: str) -> set[str]:
    """Lowercased tokens long enough to be meaningful."""
    return {token.lower() for token in _TOKEN_RE.findall(text or "") if len(token) >= _MIN_TOKEN_LEN}


def score_relevance(query: str, paper: PaperSchema) -> float:
    """Score paper relevance to the query in 0..1.

    Weighted token overlap between query terms and title/abstract
    (title 0.6 / abstract 0.4) plus a small bonus that decays over
    ~5 years since publication. Deterministic and LLM-free.
    """
    query_tokens = _tokens(query)
    if not query_tokens:
        return 0.0
    title_tokens = _tokens(paper.title)
    abstract_tokens = _tokens(paper.abstract or "")
    title_hits = sum(1 for token in query_tokens if token in title_tokens)
    abstract_hits = sum(1 for token in query_tokens if token in abstract_tokens)
    overlap = (_TITLE_WEIGHT * title_hits + _ABSTRACT_WEIGHT * abstract_hits) / len(query_tokens)
    bonus = 0.0
    if paper.published:
        published = paper.published if paper.published.tzinfo else paper.published.replace(tzinfo=timezone.utc)
        age_years = max(0.0, (datetime.now(timezone.utc) - published).days / 365.25)
        bonus = _RECENCY_BONUS_MAX * max(0.0, 1.0 - age_years / _RECENCY_DECAY_YEARS)
    return round(min(1.0, overlap + bonus), 4)
