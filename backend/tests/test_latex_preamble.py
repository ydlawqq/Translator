from pathlib import Path

from app.processing.latex_preamble import ensure_babel_support


def _write(tmp_path: Path, source: str) -> Path:
    tex = tmp_path / "main.tex"
    tex.write_text(source, encoding="utf-8")
    return tex


def test_injects_fontenc_and_babel_after_documentclass(tmp_path: Path) -> None:
    tex = _write(tmp_path, "\\documentclass{article}\n\\begin{document}\nПривет\n\\end{document}\n")
    assert ensure_babel_support(tex, "ru") is True
    patched = tex.read_text(encoding="utf-8")
    assert patched.index("\\documentclass{article}") < patched.index("\\usepackage[T2A]{fontenc}")
    # our own babel line stays out of the citation/reference machinery
    assert patched.index("\\usepackage[T2A]{fontenc}") < patched.index("\\usepackage[russian,safe=ref]{babel}")
    assert patched.count("\\usepackage[russian,safe=ref]{babel}") == 1


def test_indented_documentclass_is_found(tmp_path: Path) -> None:
    """Regression: a leading space before \\documentclass (seen in arXiv
    sources) put the packages before the class, a fatal LaTeX error."""
    tex = _write(
        tmp_path,
        "% header\n  \\documentclass[twocolumn]{dccpaper}\n\\begin{document}\nПривет\n\\end{document}\n",
    )
    assert ensure_babel_support(tex, "ru") is True
    patched = tex.read_text(encoding="utf-8")
    assert patched.index("\\documentclass[twocolumn]") < patched.index("\\usepackage[T2A]{fontenc}")


def test_english_is_noop(tmp_path: Path) -> None:
    source = "\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n"
    tex = _write(tmp_path, source)
    assert ensure_babel_support(tex, "en") is False
    assert tex.read_text(encoding="utf-8") == source


def test_unknown_language_is_noop(tmp_path: Path) -> None:
    source = "\\documentclass{article}\n\\begin{document}\n...\n\\end{document}\n"
    tex = _write(tmp_path, source)
    assert ensure_babel_support(tex, "xx") is False
    assert tex.read_text(encoding="utf-8") == source


def test_existing_babel_gets_target_appended_last(tmp_path: Path) -> None:
    source = (
        "\\documentclass{article}\n"
        "\\usepackage[english]{babel}\n"
        "\\begin{document}\nПривет\n\\end{document}\n"
    )
    tex = _write(tmp_path, source)
    assert ensure_babel_support(tex, "ru") is True
    patched = tex.read_text(encoding="utf-8")
    assert patched.count("{babel}") == 1
    assert "\\usepackage[english,russian]{babel}" in patched


def test_existing_target_babel_is_left_alone(tmp_path: Path) -> None:
    source = (
        "\\documentclass{article}\n"
        "\\usepackage[english,russian]{babel}\n"
        "\\usepackage[T2A]{fontenc}\n"
        "\\begin{document}\nПривет\n\\end{document}\n"
    )
    tex = _write(tmp_path, source)
    assert ensure_babel_support(tex, "ru") is False
    assert tex.read_text(encoding="utf-8") == source


def test_existing_fontenc_gets_t2a_appended(tmp_path: Path) -> None:
    source = (
        "\\documentclass{article}\n"
        "\\usepackage[T1]{fontenc}\n"
        "\\begin{document}\nПривет\n\\end{document}\n"
    )
    tex = _write(tmp_path, source)
    assert ensure_babel_support(tex, "ru") is True
    patched = tex.read_text(encoding="utf-8")
    assert patched.count("{fontenc}") == 1
    assert "\\usepackage[T1,T2A]{fontenc}" in patched


def test_missing_documentclass_injects_at_top(tmp_path: Path) -> None:
    tex = _write(tmp_path, "\\begin{document}\nПривет\n\\end{document}\n")
    assert ensure_babel_support(tex, "ru") is True
    patched = tex.read_text(encoding="utf-8")
    assert patched.startswith("\\usepackage[")
    assert patched.index("{babel}") < patched.index("\\begin{document}")


def test_latin_language_uses_t1(tmp_path: Path) -> None:
    tex = _write(tmp_path, "\\documentclass{article}\n\\begin{document}\nHallo\n\\end{document}\n")
    assert ensure_babel_support(tex, "de") is True
    patched = tex.read_text(encoding="utf-8")
    assert "\\usepackage[T1]{fontenc}" in patched
    assert "\\usepackage[ngerman,safe=ref]{babel}" in patched


def test_with_babel_false_sets_up_fontenc_only(tmp_path: Path) -> None:
    tex = _write(tmp_path, "\\documentclass{article}\n\\begin{document}\nПривет\n\\end{document}\n")
    assert ensure_babel_support(tex, "ru", with_babel=False) is True
    patched = tex.read_text(encoding="utf-8")
    assert "{babel}" not in patched
    assert "\\usepackage[T2A]{fontenc}" in patched
