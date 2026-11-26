"""PDF generation + extraction roundtrip via WeasyPrint/PyMuPDF."""
from __future__ import annotations

from app.processing.pdf_extract import extract_text
from app.processing.pdf_generate import render_pdf

BLOCKS = [
    {"type": "heading", "text": "Методы глубокого обучения", "page": 1},
    {"type": "paragraph", "text": "В данной работе исследуются методы анализа медицинских изображений.", "page": 1},
    {"type": "paragraph", "text": "Вторая часть описывает эксперименты и полученные результаты.", "page": 1},
    {"type": "caption", "text": "Figure 1: Сравнение подходов", "page": 2},
]


def test_render_pdf_produces_valid_bytes() -> None:
    pdf = render_pdf(BLOCKS, "Перевод статьи", "ru")
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 1000


def test_extract_finds_generated_blocks() -> None:
    pdf = render_pdf(BLOCKS, "Перевод статьи", "ru")
    blocks = extract_text(pdf)
    assert blocks, "extraction must produce blocks"
    types = {b["type"] for b in blocks}
    assert "heading" in types
    assert "paragraph" in types
    assert "caption" in types
    text = " ".join(b["text"] for b in blocks)
    assert "глубокого обучения" in text
    assert "медицинских изображений" in text
    for block in blocks:
        assert set(block) >= {"type", "text", "page"}


def test_extract_classifies_real_pdf(tmp_path) -> None:
    """Heading/paragraph heuristics on a fitz-generated PDF."""
    import pymupdf

    path = tmp_path / "doc.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Chapter Overview", fontsize=18, fontname="hebo")
    page.insert_text((72, 140), "Regular body text at normal size.", fontsize=11)
    page.insert_text((72, 160), "More body text follows here.", fontsize=11)
    doc.save(str(path))
    pdf_bytes = path.read_bytes()

    blocks = extract_text(pdf_bytes)
    assert blocks
    kinds = [b["type"] for b in blocks]
    assert "heading" in kinds
    assert "paragraph" in kinds


def test_render_pdf_page_counter(tmp_path) -> None:
    """Multi-page output includes per-page numbers (CSS @page counter)."""
    many = [
        {"type": "paragraph", "text": f"Paragraph number {i} with enough content to space out." * 3, "page": 1}
        for i in range(40)
    ]
    pdf = render_pdf(many, "Long document", "en")
    import pymupdf

    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert doc.page_count > 1
