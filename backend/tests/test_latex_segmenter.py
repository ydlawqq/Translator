"""Latex segmenter: exact roundtrip, protection rules, placeholder masking."""
from __future__ import annotations

import pytest

from app.processing.latex_segmenter import (
    PLACEHOLDER_RE,
    Segment,
    mask_translatable,
    missing_tokens,
    rebuild_latex,
    restore_placeholders,
    segment_latex,
)

FIXTURE = r"""% main paper source, first line is a comment
\documentclass[11pt]{article}
\usepackage{amsmath,amssymb,graphicx,hyperref}
\usepackage[margin=2.5cm]{geometry}

\title{Attention Mechanisms for \textbf{Medical} Image Analysis}
\author{A. Researcher\and B. Scientist}
\date{January 2024}
\newcommand{\loss}{\mathcal{L}_{\mathrm{CE}}}
% custom macro definitions are never translated

\begin{document}
\maketitle

\begin{abstract}
We propose a novel approach to segmentation using $T$-cell inspired
attention. Our method achieves \textbf{state of the art} results on
two public benchmarks, see \cite{ronneberger2015} for comparison.
\end{abstract}

\section{Introduction}
Medical imaging benefits from deep learning~\cite{smith2023, jones2022}.
The loss is defined as $\loss = -\sum_i y_i \log \hat{y}_i$ and optimized
with Adam~\cite{kingma2014}. Related work appears in Section~\ref{sec:method}.

\subsection{Contributions}
Our contributions are threefold:
\begin{itemize}
  \item A new attention block for \emph{3D} volumes.
  \item An extensive ablation over $K \in \{2, 4, 8\}$ heads.
  % note: this comment mentions math $x^2$ but must stay untouched
  \item Strong empirical results reported in Table~\ref{tab:results}.
\end{itemize}

\section{Method}\label{sec:method}
The core computation is
\begin{equation}
  \mathrm{Attention}(Q, K, V) = \mathrm{softmax}\left(\frac{QK^T}{\sqrt{d}}\right) V
  \label{eq:attention}
\end{equation}
with multi-head extension
\begin{align}
  H_1 &= W_1 X, \\
  H_2 &= W_2 Y.
\end{align}
Inline display math \[ E = mc^2 \] and \( g(x) = \nabla f(x) \) both occur.

\begin{verbatim}
def loss(y, y_hat):
    return -sum(y * log(y_hat))  # raw code, $not math$
\end{verbatim}

\begin{table}[h]
\centering
\begin{tabular}{lcc}
Method & Dice & IoU \\
\hline
Baseline & 0.82 & 0.75 \\
Ours & \textbf{0.91} & \textbf{0.87} \\
\end{tabular}
\caption{Comparison on the public \emph{Bench3D} dataset.}
\label{tab:results}
\end{table}

Further details at \url{https://example.org/project} and
\href{https://doi.org/10.1000/xyz123}{the DOI page}. Use \verb|\section{x}| raw.

\section{Conclusion}
We demonstrated that the approach works well on \$5 budgets.
\bibliography{refs}
\end{document}
"""


def _test_segments_roundtrip(source: str) -> list[Segment]:
    segments = segment_latex(source)
    assert "".join(s.text for s in segments) == source, "segments must tile the source exactly"
    for s in segments:
        assert s.kind in ("text", "protected")
        if s.kind == "protected":
            assert not s.translatable
        if s.translatable:
            assert s.kind == "text"
            assert s.text.strip(), "translatable segments carry real prose"
    return segments


def test_roundtrip_identity_on_fixture() -> None:
    _test_segments_roundtrip(FIXTURE)


def test_roundtrip_identity_edge_cases() -> None:
    cases = [
        "",
        "% only a comment\n",
        "$math only$\n",
        "\\begin{align}\na &= b\\\\\nc &= d\n\\end{align}",
        "\\begin{document}\n\\end{document}",
        "trailing backslash \\",
        "unterminated $math never closed",
        "\\begin{itemize}\n\\item one\n\\begin{itemize}\n\\item nested\n\\end{itemize}\n\\end{itemize}",
    ]
    for source in cases:
        _test_segments_roundtrip(source)


def test_comments_display_math_verbatim_preamble_protected() -> None:
    segments = segment_latex(FIXTURE)
    protected = "".join(s.text for s in segments if not s.translatable)
    # comments
    assert "% custom macro definitions are never translated" in protected
    assert "% note: this comment mentions math" in protected
    # display math + math environments
    assert "\\mathrm{Attention}" in protected
    assert "H_1 &= W_1 X" in protected
    assert "E = mc^2" in protected
    # verbatim fully protected
    assert "def loss(y, y_hat):" in protected
    # preamble commands
    assert "\\documentclass[11pt]{article}" in protected
    assert "\\newcommand{\\loss}" in protected
    assert "\\usepackage{amsmath" in protected


def test_inline_math_and_commands_stay_in_prose_blocks() -> None:
    """Inline fragments stay inside translatable paragraphs (masked later)."""
    segments = segment_latex(FIXTURE)
    translatable = "".join(s.text for s in segments if s.translatable)
    assert "$T$" in translatable
    assert "\\cite{smith2023, jones2022}" in translatable
    assert "\\ref{sec:method}" in translatable
    assert "g(x) = \\nabla f(x)" in translatable  # inline \(...\)


def test_masked_prose_hides_commands_math_ids() -> None:
    """After masking, no raw citation keys / inline math / URLs remain visible."""
    segments = segment_latex(FIXTURE)
    offset = 1
    masked_all: list[str] = []
    for segment in segments:
        if not segment.translatable:
            continue
        masked, _mapping = mask_translatable(segment.text, start=offset)
        offset += 1 + len(_mapping)
        masked_all.append(masked)
    masked_text = "\n".join(masked_all)
    assert "smith2023" not in masked_text
    assert "ronneberger2015" not in masked_text
    assert "\\cite{" not in masked_text
    assert "\\ref{sec:method}" not in masked_text
    assert "https://example.org/project" not in masked_text
    assert "$T$" not in masked_text


def test_prose_is_translatable() -> None:
    segments = segment_latex(FIXTURE)
    translatable = "".join(s.text for s in segments if s.translatable)
    assert "We propose a novel approach" in translatable
    assert "Our contributions are threefold" in translatable
    assert "A new attention block for" in translatable
    assert "Comparison on the public" in translatable  # caption text
    assert "We demonstrated that the approach" in translatable


def test_cite_ref_fragments_survive_mask_restore() -> None:
    """\\cite/\\ref arguments are never sent to the model raw; they come back
    byte-identical through placeholder masking + restore."""
    segments = segment_latex(FIXTURE)
    offset = 1
    for segment in segments:
        if not segment.translatable:
            continue
        masked, mapping = mask_translatable(segment.text, start=offset)
        offset += len(mapping)
        assert restore_placeholders(masked, mapping) == segment.text
        for token, original in mapping.items():
            assert original.strip(), "placeholder values are non-empty"


def test_mask_placeholders_and_restore() -> None:
    segments = segment_latex(FIXTURE)
    intro = next(s for s in segments if "Medical imaging benefits" in s.text)
    masked, mapping = mask_translatable(intro.text)
    assert mapping, "inline \\cite must be masked"
    for token in mapping:
        assert PLACEHOLDER_RE.fullmatch(token), f"token {token} malformed"
    assert "\\cite{smith2023" not in masked
    assert "deep learning" in masked  # prose survives masking
    restored = restore_placeholders(masked, mapping)
    assert restored == intro.text


def test_mask_inline_math_and_urls() -> None:
    text = "Costs rose from $x^2 + y$ in 2023 (see https://arxiv.org/abs/2401.12345 or mail a@b.io)."
    masked, mapping = mask_translatable(text)
    assert "$x^2 + y$" not in masked
    assert "https://arxiv.org" not in masked
    assert "a@b.io" not in masked
    assert len(mapping) >= 3
    assert restore_placeholders(masked, mapping) == text


def test_mask_unique_ids_across_segments() -> None:
    segments = segment_latex(FIXTURE)
    translatable = [s for s in segments if s.translatable]
    offset = 1
    seen_tokens: set[str] = set()
    for segment in translatable:
        _, mapping = mask_translatable(segment.text, start=offset)
        for token in mapping:
            assert token not in seen_tokens, f"duplicate token {token}"
            seen_tokens.add(token)
        offset += len(mapping)


def test_translated_prose_rebuild_keeps_structure() -> None:
    """Simulate a translation pass: prose replaced, structure preserved."""
    segments = segment_latex(FIXTURE)
    translated: list[Segment] = []
    offset = 1
    for s in segments:
        if not s.translatable:
            translated.append(s)
            continue
        masked, mapping = mask_translatable(s.text, start=offset)
        offset += len(mapping)
        # fake translation: reverse words, keep placeholders as-is
        words = masked.split(" ")
        fake = " ".join(reversed(words))
        assert all(token in fake for token in mapping)
        fake = restore_placeholders(fake, mapping)
        translated.append(Segment(text=fake, translatable=True, kind="text"))
    rebuilt = rebuild_latex(translated)
    # structure survives: document opens/closes, all math still present
    assert "\\begin{document}" in rebuilt
    assert "\\end{document}" in rebuilt
    assert "\\mathrm{Attention}" in rebuilt
    assert "def loss(y, y_hat):" in rebuilt
    assert "\\documentclass[11pt]{article}" in rebuilt
    assert "We propose a novel approach" not in rebuilt  # prose was replaced


def test_placeholder_re_match() -> None:
    assert PLACEHOLDER_RE.fullmatch("⟦M1⟧")
    assert PLACEHOLDER_RE.fullmatch("⟦C12⟧")
    assert PLACEHOLDER_RE.fullmatch("⟦U3⟧")
    assert not PLACEHOLDER_RE.fullmatch("⟦⟧")
    assert not PLACEHOLDER_RE.fullmatch("⟦m1⟧")
    # mask output never produces B-class (block marker) tokens
    _, mapping = mask_translatable("see $x^2$ and \\cite{k}")
    assert mapping and all(k[1] in "MCU" for k in mapping)


def test_missing_tokens_reports_absence_not_order() -> None:
    # The cite is masked in the first pass, the arXiv id in the second:
    # creation order (C, U) differs from text order (U, C).
    masked, mapping = mask_translatable("See arXiv:2401.12345 and \\cite{k}.")
    assert list(mapping) == ["⟦C1⟧", "⟦U2⟧"]
    assert masked.index("⟦U2⟧") < masked.index("⟦C1⟧")
    assert missing_tokens(masked, list(mapping)) == []
    # A translation may reorder placeholders (target language syntax).
    assert missing_tokens("см. ⟦C1⟧ и ⟦U2⟧", list(mapping)) == []
    assert missing_tokens("только ⟦U2⟧", list(mapping)) == ["⟦C1⟧"]


@pytest.mark.parametrize("env", ["equation", "align*", "gather", "cases", "pmatrix"])
def test_math_envs_protected(env: str) -> None:
    source = f"Before text.\n\\begin{{{env}}}\na & b \\\\ c & d\n\\end{{{env}}}\nAfter text."
    segments = segment_latex(source)
    assert "".join(s.text for s in segments) == source
    assert all("a & b" not in s.text for s in segments if s.translatable)
    assert any(s.translatable and "Before text." in s.text for s in segments)


def test_bibliography_is_not_translated() -> None:
    source = (
        "See the references.\n"
        "\\begin{thebibliography}{9}\n"
        "\\bibitem{a} A. Author, \\textit{A title}, 2020.\n"
        "\\end{thebibliography}\n"
        "After the references."
    )
    segments = segment_latex(source)
    assert "".join(s.text for s in segments) == source
    protected = "".join(s.text for s in segments if not s.translatable)
    assert "\\bibitem{a} A. Author, \\textit{A title}, 2020." in protected
    assert any(s.translatable and "After the references." in s.text for s in segments)
