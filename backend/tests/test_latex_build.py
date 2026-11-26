"""LaTeX compilation: valid doc builds to PDF bytes; invalid doc raises with log."""
from __future__ import annotations

import shutil

import pytest

from app.processing.latex_build import LatexBuildError, compile_pdf

pytestmark = pytest.mark.skipif(
    shutil.which("latexmk") is None, reason="latexmk not installed"
)

VALID_TEX = r"""\documentclass{article}
\usepackage{amsmath}
\begin{document}
\section{Numbers}
Euler's identity: $e^{i\pi} + 1 = 0$.
\[
  \int_0^\infty e^{-x} dx = 1
\]
\end{document}
"""

INVALID_TEX = r"""\documentclass{article}
\begin{document}
\section{Broken}
\undefinedcommandthatdoesnotexist{arg} and \begin{align} never closed
\end{document}
"""


def _write_doc(tmp_path, tex: str) -> tuple[object, object]:
    src = tmp_path / "src"
    src.mkdir()
    main = src / "main.tex"
    main.write_text(tex, encoding="utf-8")
    return src, main


def test_compile_valid_document(tmp_path) -> None:
    src, main = _write_doc(tmp_path, VALID_TEX)
    pdf = compile_pdf(src, main, timeout=180)
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 1000


def test_compile_does_not_touch_original_dir(tmp_path) -> None:
    src, main = _write_doc(tmp_path, VALID_TEX)
    compile_pdf(src, main, timeout=180)
    leftovers = [p.name for p in src.iterdir()]
    assert leftovers == ["main.tex"], "compilation must run in an isolated copy"


def test_compile_invalid_document_raises_with_log(tmp_path) -> None:
    src, main = _write_doc(tmp_path, INVALID_TEX)
    with pytest.raises(LatexBuildError) as excinfo:
        compile_pdf(src, main, timeout=180)
    assert excinfo.value.log_excerpt.strip(), "failure must carry a log excerpt"


def test_compile_main_tex_in_subdirectory(tmp_path) -> None:
    """Main tex nested below the root (multi-file e-print layout) must compile:
    TeX outputs land in the process CWD, not next to the input file."""
    src = tmp_path / "src"
    (src / "sections").mkdir(parents=True)
    main = src / "sections" / "main.tex"
    main.write_text(VALID_TEX, encoding="utf-8")
    (src / "sections" / "helper.tex").write_text("% helper\n", encoding="utf-8")
    pdf = compile_pdf(src, main, timeout=180)
    assert pdf.startswith(b"%PDF")


def test_compile_missing_main_tex(tmp_path) -> None:
    src, main = _write_doc(tmp_path, VALID_TEX)
    main.unlink()
    with pytest.raises(LatexBuildError):
        compile_pdf(src, main, timeout=180)
