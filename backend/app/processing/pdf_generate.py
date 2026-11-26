"""Translated-document PDF generation via WeasyPrint from clean HTML.

Math extracted from PDF mode is degraded plain text by design; we never
overlay text on the original PDF (instruction.md section 9).
"""
from __future__ import annotations

import html
import logging
from typing import Any

logger = logging.getLogger(__name__)

_CSS = """
@page {
    size: A4;
    margin: 2.2cm 2cm;
    @bottom-center { content: counter(page) " / " counter(pages); font-size: 9pt; color: #666; }
}
body { font-family: Georgia, 'Times New Roman', 'DejaVu Serif', serif;
       font-size: 11pt; line-height: 1.55; color: #1a1a1a; }
h1.document-title { font-size: 20pt; text-align: center; margin: 0 0 0.4em 0; }
p.meta { text-align: center; color: #666; font-size: 10pt; margin: 0 0 2em 0; }
h1 { font-size: 15pt; margin: 1.4em 0 0.5em 0; }
h2 { font-size: 13pt; margin: 1.2em 0 0.4em 0; }
h3 { font-size: 12pt; margin: 1em 0 0.3em 0; }
p { text-align: justify; margin: 0 0 0.75em 0; hyphens: auto; }
p.caption { font-size: 9.5pt; color: #444; margin: 0.4em auto 1em auto; max-width: 85%; }
"""


def render_pdf(blocks: list[dict[str, Any]], title: str, language: str) -> bytes:
    """Render translated text blocks into a clean A4 PDF."""
    from weasyprint import HTML

    parts = [
        "<html lang=\"" + html.escape(language) + "\"><head><meta charset=\"utf-8\">",
        "<style>", _CSS, "</style></head><body>",
        "<h1 class=\"document-title\">", html.escape(title), "</h1>",
        "<p class=\"meta\">", html.escape("Transtalor translation · " + language), "</p>",
    ]
    for block in blocks:
        text = html.escape(str(block.get("text", "")))
        kind = block.get("type", "paragraph")
        if kind == "heading":
            parts.append(f"<h2>{text}</h2>")
        elif kind == "caption":
            parts.append(f"<p class=\"caption\">{text}</p>")
        else:
            parts.append(f"<p>{text}</p>")
    parts.append("</body></html>")
    document = "".join(parts)
    pdf = HTML(string=document).write_pdf()
    logger.info("Rendered translated PDF: %d bytes, %d blocks", len(pdf), len(blocks))
    return pdf
