"""PDF text extraction with structure detection via PyMuPDF.

Produces a flat list of blocks {type, text, page} where type is one of
"heading" | "paragraph" | "caption". Repeated page headers/footers are dropped
heuristically. Extracted text is UNTRUSTED data and never executed.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any

logger = logging.getLogger(__name__)

_CAPTION_RE = re.compile(r"^(?:Figure|Fig\.|Table|Listing|Algorithm)\b")
_HEADER_FOOTER_MIN_PAGES = 3
_HEADER_FOOTER_MAX_LEN = 80


def extract_text(pdf_bytes: bytes) -> list[dict[str, Any]]:
    """Extract structured text blocks from a PDF."""
    import pymupdf

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        pages: list[list[dict[str, Any]]] = []
        for page in doc:
            pages.append(_page_blocks(page))
        body_size = _dominant_body_size(pages)
        repeated = _repeated_lines(pages)
        blocks: list[dict[str, Any]] = []
        for page_number, page_blocks in enumerate(pages, start=1):
            for block in page_blocks:
                if block["text"] in repeated:
                    continue  # page header/footer
                blocks.append(_classify(block, page_number, body_size))
        return blocks


def _page_blocks(page: Any) -> list[dict[str, Any]]:
    """Reconstruct paragraph-ish blocks from lines/spans of one page."""
    data = page.get_text("dict")
    blocks: list[dict[str, Any]] = []
    for raw in data.get("blocks", []):
        if raw.get("type") != 0:  # text blocks only (1 = image)
            continue
        lines: list[str] = []
        sizes: list[float] = []
        bold = False
        for line in raw.get("lines", []):
            line_text = "".join(span.get("text", "") for span in line.get("spans", []))
            if not line_text.strip():
                continue
            lines.append(line_text.strip())
            for span in line.get("spans", []):
                sizes.append(float(span.get("size", 0)))
                bold = bold or bool(span.get("flags", 0) & 2**4)
        if not lines:
            continue
        blocks.append(
            {
                "text": _merge_lines(lines),
                "max_size": max(sizes) if sizes else 0.0,
                "bold": bold,
            }
        )
    return blocks


def _merge_lines(lines: list[str]) -> str:
    """Join wrapped lines into one paragraph, de-hyphenating line breaks."""
    out = ""
    for line in lines:
        if out.endswith("-") and line[:1].islower():
            out = out[:-1] + line
        elif out:
            out += " " + line
        else:
            out = line
    return out.strip()


def _dominant_body_size(pages: list[list[dict[str, Any]]]) -> float:
    counter: Counter[float] = Counter()
    for page_blocks in pages:
        for block in page_blocks:
            counter[round(block["max_size"], 1)] += len(block["text"])
    if not counter:
        return 0.0
    return counter.most_common(1)[0][0]


def _repeated_lines(pages: list[list[dict[str, Any]]]) -> set[str]:
    """Short identical lines appearing on many pages: headers/footers."""
    counts: Counter[str] = Counter()
    for page_blocks in pages:
        seen: set[str] = set()
        for block in page_blocks:
            text = block["text"]
            if len(text) <= _HEADER_FOOTER_MAX_LEN:
                seen.add(text)
        counts.update(seen)
    return {
        text
        for text, count in counts.items()
        if count >= _HEADER_FOOTER_MIN_PAGES and len(pages) >= _HEADER_FOOTER_MIN_PAGES
    }


def _classify(block: dict[str, Any], page: int, body_size: float) -> dict[str, Any]:
    text = block["text"]
    if _CAPTION_RE.match(text):
        kind = "caption"
    elif (block["bold"] or (body_size and block["max_size"] > body_size * 1.15)) and len(text) < 120:
        kind = "heading"
    else:
        kind = "paragraph"
    return {"type": kind, "text": text, "page": page}
