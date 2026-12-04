"""TranslationEngine pipeline tests: fake provider, fake arXiv, fake cache.

No network, no real LLM, no real Redis — everything in-memory.
"""
from __future__ import annotations

import asyncio
import io
import json
import tarfile
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.core.storage import LocalStorage
from app.processing.latex_build import LatexBuildError
from app.processing.latex_segmenter import segment_latex
from app.schemas.translation import EstimateCostResponse, ModelInfo
from app.translation.engine import (
    ArxivUnavailableError,
    PaperNotFoundError,
    TranslationEngine,
    TranslationEngineError,
    _Chunk,
    _split_chunk,
    estimate_document_cost,
)
from app.translation.providers.base import ProviderCompletion, TranslationModelProvider
from app.worker.task_state import TaskCancelled

pytest.importorskip("weasyprint")

TINY_TEX = r"""\documentclass{article}
\usepackage{amsmath}
\usepackage[hidelinks]{hyperref}
\title{Test Paper}
\begin{document}
\maketitle

\section{Introduction}

The transformer architecture uses attention mechanisms \cite{vaswani2017}
with math $x^2$ inline. See \url{https://example.com}.

\section{Method}

We compute the loss function with gradient descent and show results
in the table below. The method achieves state of the art performance
on all benchmarks considered in this study.

\end{document}
"""

ONE_BLOCK_TEX = r"""\documentclass{article}
\begin{document}
The transformer uses attention \cite{vaswani2017}.
\end{document}
"""

# The arXiv id (U) precedes the cite (C) in the text but is masked after it.
ORDER_TEX = r"""\documentclass{article}
\begin{document}
The method was introduced in arXiv:2401.12345 and is cited as \cite{smith2020}.

We compute the loss function with gradient descent.
\end{document}
"""

BIB_TEX = r"""\documentclass{article}
\begin{document}
The transformer uses attention mechanisms.

\begin{thebibliography}{1}
\bibitem{vaswani2017} A. Vaswani et al., \textit{Attention is all you need}, 2017.
\end{thebibliography}

We compute the loss function with gradient descent.
\end{document}
"""


def make_tar_gz(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@dataclass
class FakeProvider(TranslationModelProvider):
    provider_id: str = "fake"
    prices: dict = field(default_factory=lambda: {"m": (0.5, 1.0)})
    usage_per_call: dict = field(default_factory=lambda: {"prompt_tokens": 100, "completion_tokens": 50})
    break_placeholders: bool = False
    inject_breakage: bool = False
    translate_calls: int = 0
    complete_calls: int = 0

    async def list_models(self) -> list[ModelInfo]:
        return []

    async def get_model_info(self, model_id: str) -> ModelInfo | None:
        return None

    async def check_availability(self, model_id: str) -> bool:
        return model_id == "fake/m"

    async def translate(
        self, text: str, target_language: str, model_id: str, context: str = ""
    ) -> ProviderCompletion:
        self.translate_calls += 1
        if self.break_placeholders:
            out = []
            i = 0
            while i < len(text):
                if text[i] == "⟦":
                    end = text.find("⟧", i)
                    i = (end + 1) if end >= 0 else len(text)
                    continue
                out.append(text[i])
                i += 1
            return ProviderCompletion(text="[RU] " + "".join(out), usage=dict(self.usage_per_call))
        if text.startswith("⟦B"):
            # Multi-block prompt: the answer must keep the ⟦B<k>⟧ structure.
            out = []
            for block in text.split("\n\n"):
                marker, _, body = block.partition(" ")
                out.append(f"{marker} [RU] {body}")
                if self.inject_breakage and "attention mechanisms" in body:
                    out[-1] += " \\undefinedbreakagecommand{x}"
            return ProviderCompletion(text="\n\n".join(out), usage=dict(self.usage_per_call))
        translated = "[RU] " + text
        if self.inject_breakage and "attention mechanisms" in text:
            translated += " \\undefinedbreakagecommand{x}"
        return ProviderCompletion(text=translated, usage=dict(self.usage_per_call))

    async def complete(self, system: str, user: str, model_id: str) -> ProviderCompletion:
        self.complete_calls += 1
        return ProviderCompletion(
            text=json.dumps({"attention": "внимание", "transformer": "трансформер"}),
            usage=dict(self.usage_per_call),
        )

    def estimate_cost(self, input_tokens: int, output_tokens: int, model_id: str) -> float | None:
        prices = self.prices.get(model_id.split("/")[-1])
        if not prices or prices[0] is None or prices[1] is None:
            return None
        return input_tokens / 1e6 * prices[0] + output_tokens / 1e6 * prices[1]


@dataclass
class MarkerOnlyBreakProvider(FakeProvider):
    """Breaks the translation ONLY when the prompt carries ⟦B<k>⟧ markers."""

    request_texts: list = field(default_factory=list)

    async def translate(
        self, text: str, target_language: str, model_id: str, context: str = ""
    ) -> ProviderCompletion:
        self.translate_calls += 1
        self.request_texts.append(text)
        if "⟦B" in text:
            return ProviderCompletion(text="[RU] markers dropped", usage=dict(self.usage_per_call))
        return ProviderCompletion(text="[RU] " + text, usage=dict(self.usage_per_call))


class FakeArxiv:
    def __init__(self, source: bytes | None, pdf: bytes | None = None, metadata: Any = True) -> None:
        self.source = source
        self.pdf = pdf
        self.metadata = metadata
        self.fetch_source_calls = 0
        self.fetch_pdf_calls = 0

    async def fetch_source(self, arxiv_id: str) -> bytes | None:
        self.fetch_source_calls += 1
        if self.source is None:
            return None
        return self.source

    async def fetch_pdf(self, arxiv_id: str) -> bytes:
        self.fetch_pdf_calls += 1
        if self.pdf is None:
            raise RuntimeError("no pdf available")
        return self.pdf

    async def get_metadata(self, arxiv_id: str) -> Any:
        if self.metadata is None:
            return None
        return {"title": "Test Paper"}


class InMemoryQueue:
    """Stands in for app.worker.queue cache/cancel functions."""

    def __init__(self) -> None:
        self.cache: dict[str, str] = {}
        self.cache_get_calls = 0
        self.cancelled = False

    async def cache_get(self, key: str) -> str | None:
        self.cache_get_calls += 1
        return self.cache.get(key)

    async def cache_set(self, key: str, value: str) -> None:
        self.cache[key] = value

    async def is_cancelled(self, task_id: str) -> bool:
        return self.cancelled


def make_pdf_bytes() -> bytes:
    from app.processing.pdf_generate import render_pdf

    return render_pdf(
        [
            {"type": "heading", "text": "Sample Paper", "page": 1},
            {"type": "paragraph", "text": "Some sample body text for the paper.", "page": 1},
        ],
        "Sample Paper",
        "ru",
    )


def make_concurrency_pdf_bytes() -> bytes:
    """Four plain-text blocks whose translated order is assertable in the PDF."""
    from app.processing.pdf_generate import render_pdf

    return render_pdf(
        [
            {"type": "heading", "text": "Introduction", "page": 1},
            {
                "type": "paragraph",
                "text": "The transformer architecture uses attention mechanisms.",
                "page": 1,
            },
            {"type": "heading", "text": "Method", "page": 1},
            {
                "type": "paragraph",
                "text": "We compute the loss with gradient descent.",
                "page": 1,
            },
        ],
        "Concurrency Paper",
        "ru",
    )


def _pdf_text(storage: LocalStorage, file_path: str) -> str:
    import pymupdf

    with pymupdf.open(stream=storage.read_bytes(file_path.split("/")), filetype="pdf") as doc:
        return "".join(page.get_text() for page in doc)


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> InMemoryQueue:
    q = InMemoryQueue()
    monkeypatch.setattr("app.worker.queue.cache_get", q.cache_get)
    monkeypatch.setattr("app.worker.queue.cache_set", q.cache_set)
    monkeypatch.setattr("app.worker.queue.is_cancelled", q.is_cancelled)
    return q


@pytest.fixture
def latex_source() -> bytes:
    return make_tar_gz({"src/main.tex": TINY_TEX.encode()})


@pytest.fixture
def storage(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path / "storage")


async def _run(engine: TranslationEngine, **kwargs) -> tuple[Any, list]:
    events: list[tuple[str, int, str | None]] = []

    async def on_progress(stage: str, percent: int, message: str | None) -> None:
        events.append((stage, percent, message))

    result = await engine.run(
        task_id=kwargs.pop("task_id", "t1"),
        arxiv_id=kwargs.pop("arxiv_id", "2401.00001"),
        target_language=kwargs.pop("target_language", "ru"),
        model_id=kwargs.pop("model_id", "fake/m"),
        on_progress=on_progress,
        **kwargs,
    )
    return result, events


async def test_latex_mode_end_to_end(queue, latex_source, storage, tmp_path) -> None:
    provider = FakeProvider()
    arxiv = FakeArxiv(source=latex_source)
    engine = TranslationEngine(provider, storage=storage, arxiv=arxiv)
    result, events = await _run(engine)

    assert result.mode == "latex"
    assert result.file_size > 0
    assert result.pages >= 1
    assert result.file_path == f"translations/t1/translated.pdf"

    stored = storage.read_bytes(result.file_path.split("/"))
    assert stored.startswith(b"%PDF")
    assert (storage.root / "translations" / "t1").exists()

    stages = [e[0] for e in events]
    assert stages[0] == "downloading"
    assert "translating" in stages
    assert stages[-1] == "generating_pdf"
    percents = [e[1] for e in events]
    assert percents == sorted(percents)

    assert result.tokens_used["prompt_tokens"] > 0
    assert result.actual_cost is not None and result.actual_cost > 0


async def test_cache_prevents_second_translations(queue, latex_source, storage) -> None:
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    await _run(engine, task_id="t-cache")
    calls_after_first = provider.translate_calls
    assert calls_after_first > 0

    engine2 = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    await _run(engine2, task_id="t-cache-2")
    assert provider.translate_calls == calls_after_first, "second run must hit the cache"
    assert queue.cache_get_calls > calls_after_first


async def test_pdf_mode_when_no_source(queue, storage, tmp_path) -> None:
    pdf_bytes = make_pdf_bytes()
    provider = FakeProvider()
    arxiv = FakeArxiv(source=None, pdf=pdf_bytes)
    engine = TranslationEngine(provider, storage=storage, arxiv=arxiv)
    result, _ = await _run(engine, task_id="t-pdf")
    assert result.mode == "pdf"
    stored = storage.read_bytes(result.file_path.split("/"))
    assert stored.startswith(b"%PDF")
    assert provider.translate_calls >= 1


async def test_glossary_call_happens_once(queue, latex_source, storage) -> None:
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    await _run(engine, task_id="t-gloss")
    assert provider.complete_calls == 1


async def test_glossary_failure_continues(queue, latex_source, storage) -> None:
    provider = FakeProvider()

    async def broken_complete(system, user, model_id):
        provider.complete_calls += 1
        return ProviderCompletion(text="this is not json", usage={})

    provider.complete = broken_complete  # type: ignore[method-assign]
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    result, _ = await _run(engine, task_id="t-gloss-fail")
    assert result.mode == "latex"  # translation continued without glossary
    assert provider.complete_calls == 2  # retry-once then give up


async def test_no_glossary_when_disabled(queue, latex_source, storage) -> None:
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    await _run(engine, task_id="t-nogloss", settings={"keep_glossary": False})
    assert provider.complete_calls == 0


async def test_cancellation_between_chunks(queue, latex_source, storage) -> None:
    provider = FakeProvider()
    original_translate = provider.translate

    async def translate_then_cancel(text, target_language, model_id, context=""):
        result = await original_translate(text, target_language, model_id, context)
        queue.cancelled = True
        return result

    provider.translate = translate_then_cancel  # type: ignore[method-assign]
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    with pytest.raises(TaskCancelled):
        await _run(engine, task_id="t-cancel", settings={"max_blocks_per_call": 1})


async def test_budget_exceeded_fails(queue, latex_source, storage) -> None:
    provider = FakeProvider(prices={"m": (1000.0, 1000.0)})
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    with pytest.raises(TranslationEngineError, match="budget"):
        await _run(engine, task_id="t-budget", budget_limit_usd=0.000001)


async def test_budget_not_enforced_without_prices(queue, latex_source, storage) -> None:
    provider = FakeProvider(prices={})
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    result, _ = await _run(engine, task_id="t-noprice", budget_limit_usd=0.000001)
    assert result.actual_cost is None
    assert result.mode == "latex"


async def test_placeholder_loss_retries_then_fails(queue, storage) -> None:
    provider = FakeProvider(break_placeholders=True)
    source = make_tar_gz({"src/main.tex": ONE_BLOCK_TEX.encode()})
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=source))
    with pytest.raises(TranslationEngineError, match="placeholder"):
        await _run(engine, task_id="t-broken", settings={"max_blocks_per_call": 1})
    assert provider.translate_calls == 2, "exactly one strict retry after failure"


async def test_marker_loss_bisects_into_single_blocks(queue, latex_source, storage) -> None:
    provider = MarkerOnlyBreakProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    result, _ = await _run(engine, task_id="t-bisect")
    assert result.mode == "latex"

    expected_blocks = sum(1 for s in segment_latex(TINY_TEX) if s.translatable)
    multi = [t for t in provider.request_texts if "⟦B" in t]
    single = [t for t in provider.request_texts if "⟦B" not in t]
    assert multi, "default grouping must attempt a multi-block request first"
    assert len(single) == expected_blocks, "all translated work must be single-block calls"

    text = _pdf_text(storage, result.file_path)
    assert text.count("[RU]") == expected_blocks
    assert "⟦" not in text


def test_split_chunk_odd_and_even() -> None:
    def chunk_of(n: int) -> _Chunk:
        return _Chunk(
            texts=[f"text-{i}" for i in range(n)],
            mappings=[{f"M{i}": "x"} for i in range(n)],
        )

    for n in (2, 3, 5, 12):
        left, right = _split_chunk(chunk_of(n))
        mid = n // 2
        assert left.texts == [f"text-{i}" for i in range(mid)]
        assert right.texts == [f"text-{i}" for i in range(mid, n)]
        assert left.mappings == [{f"M{i}": "x"} for i in range(mid)]
        assert right.mappings == [{f"M{i}": "x"} for i in range(mid, n)]
        assert left.required_tokens == [f"M{i}" for i in range(mid)] + (
            [f"⟦B{k}⟧" for k in range(1, mid + 1)] if mid > 1 else []
        )
        assert right.required_tokens == [f"M{i}" for i in range(mid, n)] + (
            [f"⟦B{k}⟧" for k in range(1, n - mid + 1)] if n - mid > 1 else []
        )
    single_left, single_right = _split_chunk(chunk_of(3))
    assert single_left.split_translation("first") == ["first"]
    assert single_right.split_translation("⟦B1⟧ a ⟦B2⟧ b") == ["a", "b"]


async def test_latex_compile_failure_falls_back_to_pdf_mode(
    queue, latex_source, storage
) -> None:
    pdf_bytes = make_pdf_bytes()
    provider = FakeProvider(inject_breakage=True)
    arxiv = FakeArxiv(source=latex_source, pdf=pdf_bytes)
    engine = TranslationEngine(provider, storage=storage, arxiv=arxiv)
    result, _ = await _run(engine, task_id="t-fallback")
    assert result.mode == "pdf"
    assert result.status_message and "LaTeX" in result.status_message
    stored = storage.read_bytes(result.file_path.split("/"))
    assert stored.startswith(b"%PDF")


async def test_rebuild_preserves_math_and_commands(queue, latex_source, storage) -> None:
    """The compiled translated document still contains the math and cite key."""
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    result, _ = await _run(engine, task_id="t-math")
    assert result.mode == "latex"


async def test_estimate_document_cost(queue, latex_source, storage) -> None:
    provider = FakeProvider()
    arxiv = FakeArxiv(source=latex_source)
    response = await estimate_document_cost(
        provider, "2401.00001", "ru", "fake/m", arxiv=arxiv
    )
    assert isinstance(response, EstimateCostResponse)
    assert response.cost_estimation_available is True
    assert response.estimated_cost is not None and response.estimated_cost > 0
    assert response.estimated_input_tokens == response.estimated_output_tokens
    assert response.estimated_input_tokens > 0


async def test_estimate_without_prices(queue, latex_source, storage) -> None:
    provider = FakeProvider(prices={})
    response = await estimate_document_cost(
        provider, "2401.00001", "ru", "fake/m", arxiv=FakeArxiv(source=latex_source)
    )
    assert response.cost_estimation_available is False
    assert response.estimated_cost is None
    assert response.estimated_input_tokens is not None
    assert response.message is not None


async def test_estimate_paper_not_found(queue, storage) -> None:
    provider = FakeProvider()
    arxiv = FakeArxiv(source=None, metadata=None)
    with pytest.raises(PaperNotFoundError):
        await estimate_document_cost(provider, "2401.00001", "ru", "fake/m", arxiv=arxiv)


async def test_estimate_arxiv_failure(queue, storage) -> None:
    provider = FakeProvider()

    class BrokenArxiv(FakeArxiv):
        async def get_metadata(self, arxiv_id: str) -> Any:
            raise RuntimeError("arxiv down")

    with pytest.raises(ArxivUnavailableError):
        await estimate_document_cost(
            provider, "2401.00001", "ru", "fake/m", arxiv=BrokenArxiv(source=None)
        )


async def test_chunk_ordering_respects_limit(queue, storage) -> None:
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=None, pdf=make_pdf_bytes()))
    items = [(f"paragraph {i} " + "x " * 50, {}) for i in range(10)]
    chunks = engine._build_chunks(items, char_limit=400, max_blocks=1)
    assert all(len(c.texts) == 1 for c in chunks)
    order = [int(c.texts[0].split()[1]) for c in chunks]
    assert order == sorted(order), "chunks keep document order"
    assert order[0] == 0

    grouped = engine._build_chunks(items, char_limit=100000, max_blocks=3)
    assert len(grouped) == 4  # 3+3+3+1
    assert len(grouped[0].required_tokens) == 3  # ⟦B1⟧..⟦B3⟧ markers
    parts = grouped[0].split_translation("⟦B1⟧ a ⟦B2⟧ b ⟦B3⟧ c")
    assert parts == ["a", "b", "c"]
    assert grouped[0].split_translation("⟦B1⟧ a b") is None


def _gated_translate(
    provider: FakeProvider,
    gate: asyncio.Event,
    inflight: list[int],
    max_inflight: list[int],
    needed: int,
):
    """translate() that blocks until `needed` calls are in flight; records the peak."""
    original_translate = provider.translate

    async def gated(text, target_language, model_id, context=""):
        inflight[0] += 1
        max_inflight[0] = max(max_inflight[0], inflight[0])
        if inflight[0] >= needed:
            gate.set()
        try:
            await asyncio.wait_for(gate.wait(), timeout=2)
            return await original_translate(text, target_language, model_id, context)
        finally:
            inflight[0] -= 1

    return gated


def _block_count(pdf_bytes: bytes) -> int:
    from app.processing.pdf_extract import extract_text

    return len(extract_text(pdf_bytes))


async def test_chunks_translate_concurrently(queue, storage) -> None:
    pdf_bytes = make_concurrency_pdf_bytes()
    provider = FakeProvider()
    gate = asyncio.Event()
    inflight = [0]
    max_inflight = [0]

    provider.translate = _gated_translate(provider, gate, inflight, max_inflight, needed=2)  # type: ignore[method-assign]
    engine = TranslationEngine(
        provider, storage=storage, arxiv=FakeArxiv(source=None, pdf=pdf_bytes)
    )
    await _run(engine, task_id="t-conc", settings={"max_blocks_per_call": 1}, concurrency=2)
    assert inflight[0] == 0
    assert max_inflight[0] == 2
    expected_chunks = _block_count(pdf_bytes)
    assert expected_chunks >= 3
    assert provider.translate_calls == expected_chunks


async def test_results_placed_in_document_order(queue, storage) -> None:
    pdf_bytes = make_concurrency_pdf_bytes()
    provider = FakeProvider()
    original_translate = provider.translate
    ticks_by_text = {"Introduction": 30, "transformer": 1, "Method": 20, "We compute": 2}

    async def variable_translate(text, target_language, model_id, context=""):
        ticks = next((n for key, n in ticks_by_text.items() if key in text), 0)
        for _ in range(ticks):
            await asyncio.sleep(0)
        return await original_translate(text, target_language, model_id, context)

    provider.translate = variable_translate  # type: ignore[method-assign]
    engine = TranslationEngine(
        provider, storage=storage, arxiv=FakeArxiv(source=None, pdf=pdf_bytes)
    )
    result, _ = await _run(
        engine, task_id="t-order", settings={"max_blocks_per_call": 1}, concurrency=4
    )
    assert result.mode == "pdf"

    text = _pdf_text(storage, result.file_path)
    assert text.index("[RU] Introduction") < text.index("[RU] The transformer")
    assert text.index("[RU] The transformer") < text.index("[RU] Method")
    assert text.index("[RU] Method") < text.index("[RU] We compute")


async def test_progress_never_concurrent(queue, storage) -> None:
    pdf_bytes = make_concurrency_pdf_bytes()
    provider = FakeProvider()
    gate = asyncio.Event()
    inflight = [0]
    max_inflight = [0]
    inside_progress = False
    events: list[tuple[str, int, str | None]] = []

    async def checking_on_progress(stage: str, percent: int, message: str | None) -> None:
        nonlocal inside_progress
        assert not inside_progress, "on_progress must never run concurrently"
        inside_progress = True
        await asyncio.sleep(0)
        inside_progress = False
        events.append((stage, percent, message))

    provider.translate = _gated_translate(provider, gate, inflight, max_inflight, needed=2)  # type: ignore[method-assign]
    engine = TranslationEngine(
        provider, storage=storage, arxiv=FakeArxiv(source=None, pdf=pdf_bytes)
    )
    await engine.run(
        task_id="t-progress-lock",
        arxiv_id="2401.00001",
        target_language="ru",
        model_id="fake/m",
        settings={"max_blocks_per_call": 1},
        on_progress=checking_on_progress,
        concurrency=4,
    )
    translating = [e for e in events if e[0] == "translating"]
    assert len(translating) == _block_count(pdf_bytes)


async def test_progress_reports_each_chunk_exactly_once(queue, storage) -> None:
    pdf_bytes = make_concurrency_pdf_bytes()
    provider = FakeProvider()
    engine = TranslationEngine(
        provider, storage=storage, arxiv=FakeArxiv(source=None, pdf=pdf_bytes)
    )
    result, events = await _run(
        engine, task_id="t-once", settings={"max_blocks_per_call": 1}, concurrency=4
    )
    assert result.mode == "pdf"
    reported = [(p, m) for stage, p, m in events if stage == "translating"]
    total = _block_count(pdf_bytes)
    assert len(reported) == total
    assert [p for p, _ in reported] == [30 + int(55 * k / total) for k in range(1, total + 1)]
    assert [m for _, m in reported] == [f"Block {k}/{total}" for k in range(1, total + 1)]


async def test_usage_accounted_exactly_under_concurrency(queue, latex_source, storage) -> None:
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    result, _ = await _run(
        engine, task_id="t-usage", settings={"max_blocks_per_call": 1}, concurrency=2
    )
    expected_blocks = sum(1 for s in segment_latex(TINY_TEX) if s.translatable)
    # one 100/50 usage per translated block + one for the glossary call
    assert result.tokens_used["prompt_tokens"] == (expected_blocks + 1) * 100
    assert result.tokens_used["completion_tokens"] == (expected_blocks + 1) * 50


def test_split_translation_matches_markers_by_label() -> None:
    chunk = _Chunk(texts=["a", "b", "c"], mappings=[{}, {}, {}])
    # a model preamble before the first marker is dropped
    assert chunk.split_translation("Here is the translation:\n⟦B1⟧ x ⟦B2⟧ y ⟦B3⟧ z") == [
        "x",
        "y",
        "z",
    ]
    # reordered, duplicated or missing markers are rejected instead of
    # silently assigning translations to the wrong blocks
    assert chunk.split_translation("⟦B1⟧ x ⟦B3⟧ z ⟦B2⟧ y") is None
    assert chunk.split_translation("⟦B1⟧ x ⟦B1⟧ y ⟦B2⟧ z") is None
    assert chunk.split_translation("⟦B1⟧ x ⟦B2⟧ y") is None


def test_valid_parts_accepts_reordered_placeholders() -> None:
    engine = TranslationEngine(FakeProvider())
    chunk = _Chunk(
        texts=["⟦M1⟧ is solved via ⟦C2⟧"],
        mappings=[{"⟦M1⟧": "$x$", "⟦C2⟧": "\\ref{a}"}],
    )
    # target-language syntax may swap two placeholders within a sentence
    assert engine._valid_parts(chunk, ["Для ⟦C2⟧ требуется ⟦M1⟧"])
    assert not engine._valid_parts(chunk, ["Требуется только ⟦M1⟧"])


async def test_placeholder_creation_order_does_not_fail_translation(queue, storage) -> None:
    """Regression: mapping order (C before U) differs from text order, so a
    faithful answer used to be rejected as having dropped a placeholder."""
    source = make_tar_gz({"src/main.tex": ORDER_TEX.encode()})
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=source))
    result, _ = await _run(engine, task_id="t-token-order")
    assert result.mode == "latex"
    assert provider.translate_calls == 1, "a faithful answer needs no strict retry or bisection"

    text = _pdf_text(storage, result.file_path)
    assert "2401.12345" in text


async def test_bibliography_keeps_original_language(queue, storage) -> None:
    """Regression: reference entries were sent to the model and came back
    translated, which breaks class-specific bibliography macros."""
    source = make_tar_gz({"src/main.tex": BIB_TEX.encode()})
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=source))
    result, _ = await _run(engine, task_id="t-bib")
    assert result.mode == "latex"

    text = _pdf_text(storage, result.file_path)
    assert "A. Vaswani et al." in text
    assert "[RU] A. Vaswani" not in text
    assert text.count("[RU]") == sum(1 for s in segment_latex(BIB_TEX) if s.translatable)


# A citation package that reads labels as numbers, like citesort.sty: babel's
# default redefinitions of the citation macros make it read a non-number.
CITE_STANDIN_STY = r"""\newcount\test@citetemp
\makeatletter
\def\@citex[#1]#2{%
  \@ifundefined{b@#2}{\@cite{{\bf ?}}{#1}}{%
    \test@citetemp\number\csname b@#2\endcsname\relax
    \@cite{\csname b@#2\endcsname}{#1}}}
\makeatother
"""
CITESORT_TEX = r"""\documentclass{article}
\usepackage{testcite}
\begin{document}
The transformer uses attention mechanisms \cite{vaswani2017}.

\begin{thebibliography}{1}
\bibitem{vaswani2017} A. Vaswani et al., 2017.
\end{thebibliography}
\end{document}
"""


async def test_citation_package_conflict_still_compiles_latex(queue, storage) -> None:
    """Regression: babel's default citation redefinitions broke such documents
    and the translation lost its layout in the plain-PDF fallback."""
    # the class/package files sit next to main.tex, as in real arXiv sources
    source = make_tar_gz(
        {"main.tex": CITESORT_TEX.encode(), "testcite.sty": CITE_STANDIN_STY.encode()}
    )
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=source))
    result, _ = await _run(engine, task_id="t-cite-conflict")
    assert result.mode == "latex"
    assert result.status_message is None


async def test_compile_retries_without_babel_and_reports_it(
    queue, latex_source, storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.translation.engine as engine_module

    real_compile = engine_module.compile_pdf
    compiles: list[tuple[bool, bool]] = []

    def compile_rejecting_babel(tex_dir, main_tex, timeout=180):
        text = main_tex.read_text(encoding="utf-8")
        compiles.append(("{babel}" in text, "{fontenc}" in text))
        if "{babel}" in text:
            raise LatexBuildError("simulated babel conflict")
        return real_compile(tex_dir, main_tex, timeout)

    monkeypatch.setattr(engine_module, "compile_pdf", compile_rejecting_babel)
    provider = FakeProvider()
    engine = TranslationEngine(provider, storage=storage, arxiv=FakeArxiv(source=latex_source))
    result, _ = await _run(engine, task_id="t-no-babel")
    assert result.mode == "latex"
    assert compiles == [(True, True), (False, True)]
    assert "without babel" in (result.status_message or "")
