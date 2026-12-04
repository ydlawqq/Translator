# noqa: SIZE_OK — one pipeline orchestrator: run stages share engine-scoped
# state (usage/cost accounting, mode fallback, progress), and cost estimation
# reuses the same document plumbing; splitting would scatter that state.
"""Translation Engine: document translation pipeline (instruction.md sections 8-10).

Stages: download -> extract -> process -> translate -> generate PDF.
Pure domain orchestration: DB state and SSE events live with the worker
handler; the engine reports progress through the on_progress callback and
returns the produced artifact.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.arxiv.interfaces import get_arxiv_client
from app.core.storage import LocalStorage, get_storage
from app.processing.latex_build import LatexBuildError, compile_pdf
from app.processing.latex_preamble import ensure_babel_support
from app.processing.latex_segmenter import (
    PLACEHOLDER_CLOSE,
    PLACEHOLDER_OPEN,
    Segment,
    mask_translatable,
    rebuild_latex,
    restore_placeholders,
    segment_latex,
    missing_tokens,
)
from app.processing.pdf_extract import extract_text
from app.processing.pdf_generate import render_pdf
from app.processing.source_unpack import SourceUnpackError, find_main_tex, unpack_source
from app.schemas.common import SUPPORTED_LANGUAGES
from app.schemas.translation import (
    DEFAULT_MAX_BLOCKS_PER_CALL,
    DEFAULT_TRANSLATION_CONCURRENCY,
    EstimateCostResponse,
)
from app.translation.providers.base import ProviderError, TranslationModelProvider
from app.worker import queue as taskqueue
from app.worker import task_state

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, int, str | None], Awaitable[None]]

DEFAULT_CHUNK_CHAR_LIMIT = 6000
TOKENS_PER_CHAR = 3.5
MAX_GLOSSARY_CHARS = 4000
MAX_FALLBACK_BLOCKS = 400


class TranslationEngineError(Exception):
    """User-readable translation failure."""


class PaperNotFoundError(TranslationEngineError):
    pass


class ArxivUnavailableError(TranslationEngineError):
    pass


class IncompleteTranslation(TranslationEngineError):
    """Marker validation failed after the strict retry; bisectable when multi-block."""


@dataclass
class _Chunk:
    """A group of masked translatable segments sent to the model as one call."""

    texts: list[str]
    mappings: list[dict[str, str]]

    @property
    def char_len(self) -> int:
        return sum(len(t) for t in self.texts)

    @property
    def text(self) -> str:
        """The literal prompt payload: markers prefix each sub-segment."""
        if len(self.texts) == 1:
            return self.texts[0]
        return "\n\n".join(
            f"{PLACEHOLDER_OPEN}B{k}{PLACEHOLDER_CLOSE} {text}"
            for k, text in enumerate(self.texts, start=1)
        )

    @property
    def required_tokens(self) -> list[str]:
        tokens = [t for m in self.mappings for t in m]
        if len(self.texts) > 1:
            tokens += [f"{PLACEHOLDER_OPEN}B{k}{PLACEHOLDER_CLOSE}" for k in range(1, len(self.texts) + 1)]
        return tokens

    def split_translation(self, raw: str) -> list[str] | None:
        """Split the translated chunk back into per-segment strings, or None
        when the ⟦B<k>⟧ markers did not survive (missing, duplicated or
        reordered). Blocks are matched by marker label, and anything before
        the first marker (a model preamble) is dropped."""
        if len(self.texts) == 1:
            return [raw.strip()]
        markers = [
            f"{PLACEHOLDER_OPEN}B{k}{PLACEHOLDER_CLOSE}"
            for k in range(1, len(self.texts) + 1)
        ]
        starts: list[int] = []
        for marker in markers:
            if raw.count(marker) != 1:
                return None
            starts.append(raw.index(marker))
        if starts != sorted(starts):
            return None
        ends = starts[1:] + [len(raw)]
        parts = [
            raw[start + len(marker):end].strip()
            for marker, start, end in zip(markers, starts, ends)
        ]
        if any(not p for p in parts):
            return None
        return parts


def _split_chunk(chunk: _Chunk) -> tuple[_Chunk, _Chunk]:
    """Halve a chunk for marker-loss bisection (n=3 -> 1+2), keeping the
    text<->mapping pairing and document order."""
    mid = len(chunk.texts) // 2
    return (
        _Chunk(texts=chunk.texts[:mid], mappings=chunk.mappings[:mid]),
        _Chunk(texts=chunk.texts[mid:], mappings=chunk.mappings[mid:]),
    )


@dataclass
class TranslationRunResult:
    file_path: str  # storage-relative
    file_size: int
    pages: int
    mode: str  # latex | pdf
    tokens_used: dict[str, int] = field(default_factory=dict)
    actual_cost: float | None = None
    status_message: str | None = None


def _language_name(code: str) -> str:
    return SUPPORTED_LANGUAGES.get(code, code)


def _apply_translations(
    blocks: list[dict[str, Any]],
    items: list[tuple[str, dict[str, str]]],
    translated: list[str | None],
) -> None:
    """Write restored translations back into the (page-order) blocks."""
    for block, (_text, mapping), translation in zip(blocks, items, translated):
        block["text"] = (
            restore_placeholders(translation, mapping)
            if translation
            else str(block.get("text", ""))
        )


class TranslationEngine:
    """Translates one arXiv document with a user-selected model."""

    def __init__(
        self,
        provider: TranslationModelProvider,
        *,
        storage: LocalStorage | None = None,
        arxiv: Any | None = None,
    ) -> None:
        self.provider = provider
        self._storage = storage
        self._arxiv = arxiv
        self._usage = {"prompt_tokens": 0, "completion_tokens": 0}
        self._cost = 0.0
        self._cost_known = True
        # Per-_translate_chunks-invocation accounting, reset at each call.
        self._cache_hits = 0
        self._llm_calls = 0
        self._strict_retries = 0
        self._llm_seconds = 0.0
        self._units = 0

    @property
    def storage(self) -> LocalStorage:
        if self._storage is None:
            self._storage = get_storage()
        return self._storage

    @property
    def arxiv(self) -> Any:
        if self._arxiv is None:
            self._arxiv = get_arxiv_client()
        return self._arxiv

    # ------------------------------------------------------------------ run

    async def run(
        self,
        *,
        task_id: str,
        arxiv_id: str,
        target_language: str,
        model_id: str,
        settings: dict[str, Any] | None = None,
        budget_limit_usd: float | None = None,
        on_progress: ProgressCallback,
        paper_title: str | None = None,
        concurrency: int = DEFAULT_TRANSLATION_CONCURRENCY,
    ) -> TranslationRunResult:
        settings = settings or {}
        language = _language_name(target_language)
        chunk_char_limit = int(settings.get("chunk_char_limit") or DEFAULT_CHUNK_CHAR_LIMIT)
        max_blocks = max(1, int(settings.get("max_blocks_per_call") or DEFAULT_MAX_BLOCKS_PER_CALL))
        keep_glossary = bool(settings.get("keep_glossary", True))

        # download ---------------------------------------------------------
        stage_start = time.monotonic()
        await on_progress("downloading", 2, "Downloading document from arXiv")
        mode = "latex"
        pdf_bytes: bytes | None = None
        source_bytes = await self._fetch_source(arxiv_id)
        if source_bytes is None:
            mode = "pdf"
            pdf_bytes = await self._fetch_pdf(arxiv_id)
        await task_state.check_cancelled(task_id)
        logger.info(
            "Task %s: stage downloading took %.1fs", task_id, time.monotonic() - stage_start
        )

        # extract ----------------------------------------------------------
        stage_start = time.monotonic()
        await on_progress("extracting", 10, "Extracting document contents")
        workdir = Path(tempfile.mkdtemp(prefix=f"transtalor-{task_id[:8]}-"))
        try:
            main_tex: Path | None = None
            if mode == "latex":
                try:
                    unpack_source(source_bytes, workdir)
                    main_tex = find_main_tex(workdir)
                except SourceUnpackError as exc:
                    logger.warning("Task %s: source unpack failed: %s", task_id, exc)
                if main_tex is None:
                    mode = "pdf"
                    pdf_bytes = await self._fetch_pdf(arxiv_id)
            blocks: list[dict[str, Any]] = []
            if mode == "latex":
                source = main_tex.read_text(encoding="utf-8", errors="replace")
            else:
                blocks = await asyncio.to_thread(extract_text, pdf_bytes)
            logger.info(
                "Task %s: stage extracting took %.1fs", task_id, time.monotonic() - stage_start
            )

            # process ------------------------------------------------------
            stage_start = time.monotonic()
            await on_progress("processing", 20, "Segmenting document")
            if mode == "latex":
                segments = await asyncio.to_thread(segment_latex, source)
                items = self._mask_segments(segments)
                glossary_text = self._latex_glossary_text(segments, items)
            else:
                segments = []
                items = []
                for block in blocks:
                    masked, mapping = mask_translatable(str(block.get("text", "")))
                    items.append((masked, mapping))
                glossary_text = "\n\n".join(
                    t for t, _ in items[:2]
                )
            chunks = self._build_chunks(items, chunk_char_limit, max_blocks)
            await on_progress(
                "processing", 30, f"Prepared {len(chunks)} block(s) for translation"
            )

            # translate ----------------------------------------------------
            glossary: dict[str, str] = {}
            if keep_glossary and glossary_text.strip():
                glossary = await self._build_glossary(glossary_text, language, model_id)
            logger.info(
                "Task %s: stage processing took %.1fs", task_id, time.monotonic() - stage_start
            )

            stage_start = time.monotonic()
            translated_items: list[str | None] = [None] * len(items)
            await self._translate_chunks(
                task_id=task_id,
                chunks=chunks,
                translated=translated_items,
                language=language,
                target_language=target_language,
                model_id=model_id,
                glossary=glossary,
                budget_limit_usd=budget_limit_usd,
                on_progress=on_progress,
                concurrency=concurrency,
            )
            logger.info(
                "Task %s: stage translating took %.1fs", task_id, time.monotonic() - stage_start
            )

            # generate PDF --------------------------------------------------
            stage_start = time.monotonic()
            await on_progress("generating_pdf", 85, "Generating translated document")
            status_note: str | None = None
            fallback_done = False
            if mode == "latex":
                final_segments = self._rebuild_segments(segments, items, translated_items)
                translated_source = rebuild_latex(final_segments)
                try:
                    pdf_bytes, status_note = await self._compile_latex(
                        task_id, workdir, main_tex, translated_source, target_language
                    )
                except LatexBuildError as exc:
                    logger.warning(
                        "Task %s: LaTeX compile failed, falling back to PDF mode: %s",
                        task_id, exc,
                    )
                    status_note = (
                        "LaTeX compilation failed; the document was re-translated "
                        "in plain-text (PDF) mode instead"
                    )
                    mode = "pdf"
                    if pdf_bytes is None:
                        pdf_bytes = await self._fetch_pdf(arxiv_id)
                    blocks = await asyncio.to_thread(extract_text, pdf_bytes)
                    fb_items = [
                        mask_translatable(str(b.get("text", ""))) for b in blocks[:MAX_FALLBACK_BLOCKS]
                    ]
                    fb_chunks = self._build_chunks(fb_items, chunk_char_limit, max_blocks)
                    fb_translated: list[str | None] = [None] * len(fb_items)
                    await self._translate_chunks(
                        task_id=task_id,
                        chunks=fb_chunks,
                        translated=fb_translated,
                        language=language,
                        target_language=target_language,
                        model_id=model_id,
                        glossary=glossary,
                        budget_limit_usd=budget_limit_usd,
                        on_progress=on_progress,
                        stage="generating_pdf",
                        concurrency=concurrency,
                    )
                    _apply_translations(blocks[:MAX_FALLBACK_BLOCKS], fb_items, fb_translated)
                    blocks = blocks[:MAX_FALLBACK_BLOCKS]
                    fallback_done = True
            if mode == "pdf":
                if not fallback_done:
                    _apply_translations(blocks, items, translated_items)
                title = paper_title or arxiv_id
                pdf_bytes = await asyncio.to_thread(render_pdf, blocks, title, target_language)

            pages = await asyncio.to_thread(self._count_pages, pdf_bytes)
            # result ---------------------------------------------------------
            parts = ["translations", task_id, "translated.pdf"]
            await asyncio.to_thread(self.storage.write, parts, pdf_bytes)
            logger.info(
                "Task %s: stage generating_pdf took %.1fs", task_id, time.monotonic() - stage_start
            )
            return TranslationRunResult(
                file_path="/".join(parts),
                file_size=len(pdf_bytes),
                pages=pages,
                mode=mode,
                tokens_used=dict(self._usage),
                actual_cost=self._cost if self._cost_known else None,
                status_message=status_note,
            )
        finally:
            await asyncio.to_thread(shutil.rmtree, workdir, ignore_errors=True)

    async def _compile_latex(
        self,
        task_id: str,
        workdir: Path,
        main_tex: Path,
        translated_source: str,
        target_language: str,
    ) -> tuple[bytes, str | None]:
        """Compile the translated document into PDF bytes.

        babel keeps the layout features of the original but can collide with
        a document class or package; when that happens the document is
        compiled once more with the font encoding alone (captions then keep
        their English wording) and the returned note says so. Raises
        LatexBuildError when the document compiles neither way.
        """
        main_tex.write_text(translated_source, encoding="utf-8")
        injected = await asyncio.to_thread(ensure_babel_support, main_tex, target_language)
        if injected:
            logger.info(
                "Task %s: injected babel/fontenc (%s) for translated output",
                task_id, target_language,
            )
        try:
            return await asyncio.to_thread(compile_pdf, workdir, main_tex, 180), None
        except LatexBuildError as exc:
            if not injected:
                raise
            logger.warning(
                "Task %s: compile failed with babel, retrying with fontenc only: %s",
                task_id, exc,
            )
            main_tex.write_text(translated_source, encoding="utf-8")
            await asyncio.to_thread(
                ensure_babel_support, main_tex, target_language, with_babel=False
            )
            pdf = await asyncio.to_thread(compile_pdf, workdir, main_tex, 180)
            return pdf, "Compiled without babel: figure and table captions keep their English wording"

    # ------------------------------------------------------------ stages

    def _mask_segments(self, segments: list[Segment]) -> list[tuple[str, dict[str, str]]]:
        items: list[tuple[str, dict[str, str]]] = []
        offset = 1
        for segment in segments:
            if not segment.translatable:
                continue
            masked, mapping = mask_translatable(segment.text, start=offset)
            items.append((masked, mapping))
            offset += len(mapping)
        return items

    def _latex_glossary_text(
        self, segments: list[Segment], items: list[tuple[str, dict[str, str]]]
    ) -> str:
        """Excerpt for glossary extraction: the first translatable segments
        (right after \\begin{abstract} when one exists)."""
        return "\n\n".join(t for t, _ in items[:2])[:MAX_GLOSSARY_CHARS]

    def _build_chunks(
        self, items: list[tuple[str, dict[str, str]]], char_limit: int, max_blocks: int
    ) -> list[_Chunk]:
        """Greedy grouping in document order up to the char/block limits."""
        chunks: list[_Chunk] = []
        current: list[tuple[str, dict[str, str]]] = []
        for item in items:
            prospective = sum(len(t) for t, _ in current) + len(item[0])
            if current and (
                len(current) + 1 > max_blocks or prospective > char_limit
            ):
                chunks.append(
                    _Chunk(
                        texts=[t for t, _ in current],
                        mappings=[m for _, m in current],
                    )
                )
                current = []
            current.append(item)
        if current:
            chunks.append(
                _Chunk(texts=[t for t, _ in current], mappings=[m for _, m in current])
            )
        return chunks

    async def _build_glossary(
        self,
        excerpt: str,
        language: str,
        model_id: str,
    ) -> dict[str, str]:
        from app.translation.providers.openai_compatible import (
            build_glossary_prompt,
            parse_glossary_json,
        )

        system, user = build_glossary_prompt(excerpt, language)
        for attempt in (1, 2):
            try:
                completion = await self.provider.complete(system, user, model_id)
                self._account_usage(completion.usage, model_id)
                glossary = parse_glossary_json(completion.text)
                if glossary:
                    logger.info("Glossary built: %d terms", len(glossary))
                    return glossary
            except (ProviderError, ValueError) as exc:
                logger.warning("Glossary attempt %d failed: %s", attempt, exc)
        logger.warning("Continuing without glossary")
        return {}

    async def _translate_chunks(
        self,
        *,
        task_id: str,
        chunks: list[_Chunk],
        translated: list[str | None],
        language: str,
        target_language: str,
        model_id: str,
        glossary: dict[str, str],
        budget_limit_usd: float | None,
        on_progress: ProgressCallback,
        stage: str = "translating",
        concurrency: int = DEFAULT_TRANSLATION_CONCURRENCY,
    ) -> None:
        total = len(chunks)
        self._cache_hits = 0
        self._llm_calls = 0
        self._strict_retries = 0
        self._llm_seconds = 0.0
        self._units = 0
        wall_start = time.monotonic()
        semaphore = asyncio.Semaphore(max(1, concurrency))
        progress_lock = asyncio.Lock()
        completed = 0

        async def translate_one(index: int, chunk: _Chunk) -> None:
            nonlocal completed
            async with semaphore:
                await task_state.check_cancelled(task_id)
                self._enforce_budget(budget_limit_usd)
                chunk_start = time.monotonic()
                hits_before = self._cache_hits
                parts = await self._translate_unit(
                    chunk, language, target_language, model_id, glossary
                )
                self._enforce_budget(budget_limit_usd)
                for local, part in enumerate(parts):
                    global_index = sum(len(c.texts) for c in chunks[:index]) + local
                    translated[global_index] = part
            async with progress_lock:
                completed += 1
                percent = 30 + int(55 * completed / total) if stage == "translating" else 88
                message = f"Block {completed}/{total}"
                if stage != "translating":
                    message = f"Fallback translation {completed}/{total}"
                logger.debug(
                    "Task %s: chunk %d/%d took %.2fs (cache hits: %d)",
                    task_id, completed, total, time.monotonic() - chunk_start,
                    self._cache_hits - hits_before,
                )
                await on_progress(stage, percent, message)

        tasks = [
            asyncio.create_task(translate_one(index, chunk))
            for index, chunk in enumerate(chunks)
        ]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        await task_state.check_cancelled(task_id)
        logger.info(
            "Task %s: stage %s: %d units in %.1fs wall (cache hits: %d, "
            "LLM calls: %d, strict retries: %d, LLM time: %.1fs)",
            task_id, stage, self._units, time.monotonic() - wall_start,
            self._cache_hits, self._llm_calls, self._strict_retries, self._llm_seconds,
        )
        # A None left here would ship an untranslated block silently; fail loud.
        if any(t is None for t in translated):
            raise TranslationEngineError("Internal error: some blocks were not translated")

    async def _translate_unit(
        self,
        chunk: _Chunk,
        language: str,
        target_language: str,
        model_id: str,
        glossary: dict[str, str],
    ) -> list[str]:
        """Translate one cacheable unit: cache lookup -> LLM call -> on marker
        loss, bisect a multi-block chunk and translate the halves."""
        self._units += 1
        cache_key = hashlib.sha256(
            f"{self.provider.provider_id}|{model_id}|{target_language}|{chunk.text}".encode()
        ).hexdigest()
        cached = await taskqueue.cache_get(cache_key)
        parts: list[str] | None = None
        if cached:
            try:
                loaded = json.loads(cached)
                if isinstance(loaded, list) and self._valid_parts(chunk, loaded):
                    parts = loaded
            except json.JSONDecodeError:
                logger.warning("Corrupt cache entry %s ignored", cache_key[:12])
        if parts is not None:
            self._cache_hits += 1
            return parts
        try:
            parts = await self._translate_chunk_once(
                chunk, language, model_id, glossary, strict=False
            )
        except IncompleteTranslation:
            if len(chunk.texts) == 1:
                raise
            logger.info(
                "Chunk with %d blocks lost markers after the strict retry; translating halves",
                len(chunk.texts),
            )
            left, right = _split_chunk(chunk)
            return (
                await self._translate_unit(left, language, target_language, model_id, glossary)
                + await self._translate_unit(right, language, target_language, model_id, glossary)
            )
        await taskqueue.cache_set(cache_key, json.dumps(parts, ensure_ascii=False))
        return parts

    def _valid_parts(self, chunk: _Chunk, parts: list[Any]) -> bool:
        if len(parts) != len(chunk.texts):
            return False
        for part, mapping in zip(parts, chunk.mappings):
            if not isinstance(part, str) or not part.strip():
                return False
            if missing_tokens(part, list(mapping)):
                return False
        return True

    async def _translate_chunk_once(
        self,
        chunk: _Chunk,
        language: str,
        model_id: str,
        glossary: dict[str, str],
        strict: bool,
    ) -> list[str]:
        context = self._chunk_context(glossary, strict)
        llm_start = time.monotonic()
        completion = await self.provider.translate(chunk.text, language, model_id, context)
        self._llm_seconds += time.monotonic() - llm_start
        self._llm_calls += 1
        self._account_usage(completion.usage, model_id)
        raw = completion.text
        parts = chunk.split_translation(raw)
        if parts is None or not self._valid_parts(chunk, parts):
            if not strict:
                self._strict_retries += 1
                logger.info("Chunk translation incomplete; retrying once (strict)")
                return await self._translate_chunk_once(
                    chunk, language, model_id, glossary, strict=True
                )
            missing = missing_tokens(raw, chunk.required_tokens)
            detail = (
                f"({', '.join(missing[:5])})" if missing else "(structure or block markers)"
            )
            raise IncompleteTranslation(
                "Translation incomplete: the model dropped required placeholder "
                f"tokens {detail}. Please retry or choose another model."
            )
        return parts

    def _chunk_context(self, glossary: dict[str, str], strict: bool) -> str:
        parts: list[str] = []
        if glossary:
            parts.append(
                "Glossary of domain terms (translate consistently):\n"
                + json.dumps(glossary, ensure_ascii=False, indent=0)
            )
        if strict:
            parts.append(
                "CRITICAL: the previous answer was incomplete. You MUST keep every "
                f"{PLACEHOLDER_OPEN}...\u27e7 placeholder token exactly as written, "
                "and preserve the ⟦B<number>⟧ block markers."
            )
        return "\n\n".join(parts)

    def _rebuild_segments(
        self,
        segments: list[Segment],
        items: list[tuple[str, dict[str, str]]],
        translated: list[str | None],
    ) -> list[Segment]:
        out: list[Segment] = []
        cursor = 0
        for segment in segments:
            if not segment.translatable:
                out.append(segment)
                continue
            translation = translated[cursor] if cursor < len(translated) else None
            mapping = items[cursor][1] if cursor < len(items) else {}
            cursor += 1
            if translation is None:
                out.append(segment)
            else:
                text = restore_placeholders(translation, mapping)
                out.append(Segment(text=text, translatable=True, kind="text"))
        return out

    def _account_usage(self, usage: dict[str, int], model_id: str) -> None:
        self._usage["prompt_tokens"] += usage.get("prompt_tokens", 0)
        self._usage["completion_tokens"] += usage.get("completion_tokens", 0)
        try:
            model_cost = self.provider.estimate_cost(
                usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), model_id
            )
        except Exception:  # noqa: BLE001 - cost accounting must never break translation
            model_cost = None
        if model_cost is None:
            if self._cost_known:
                logger.info("Provider prices unknown; cost estimation disabled for this run")
            self._cost_known = False
        else:
            self._cost += model_cost

    def _enforce_budget(self, budget_limit_usd: float | None) -> None:
        if budget_limit_usd is None or not self._cost_known:
            return
        if self._cost > budget_limit_usd:
            raise TranslationEngineError(
                f"Translation stopped: estimated cost ${self._cost:.4f} exceeds "
                f"the budget limit of ${budget_limit_usd:.2f}"
            )

    # -------------------------------------------------------------- helpers

    async def _fetch_source(self, arxiv_id: str) -> bytes | None:
        try:
            return await self.arxiv.fetch_source(arxiv_id)
        except Exception as exc:  # ArxivError protocol: transport/API failure
            raise ArxivUnavailableError(
                f"Failed to download LaTeX source for {arxiv_id}: {exc}"
            ) from exc

    async def _fetch_pdf(self, arxiv_id: str) -> bytes:
        try:
            return await self.arxiv.fetch_pdf(arxiv_id)
        except Exception as exc:
            raise ArxivUnavailableError(
                f"Failed to download PDF for {arxiv_id}: {exc}"
            ) from exc

    @staticmethod
    def _count_pages(pdf_bytes: bytes) -> int:
        import pymupdf

        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            return doc.page_count


# --------------------------------------------------------------- cost estimate


async def estimate_document_cost(
    provider: TranslationModelProvider,
    arxiv_id: str,
    target_language: str,
    model_id: str,
    *,
    arxiv: Any | None = None,
) -> EstimateCostResponse:
    """Estimate tokens/cost for translating one document (cached download)."""
    engine = TranslationEngine(provider, arxiv=arxiv)
    client = engine.arxiv
    try:
        metadata = await client.get_metadata(arxiv_id)
    except Exception as exc:
        raise ArxivUnavailableError(f"arXiv request failed: {exc}") from exc
    if metadata is None:
        raise PaperNotFoundError(f"Paper {arxiv_id} not found on arXiv")

    chars = 0
    source = None
    try:
        source = await client.fetch_source(arxiv_id)
    except Exception as exc:
        raise ArxivUnavailableError(f"Failed to download document: {exc}") from exc
    if source is not None:
        with tempfile.TemporaryDirectory(prefix="transtalor-est-") as tmp:
            try:
                unpack_source(source, Path(tmp))
                main_tex = find_main_tex(Path(tmp))
                if main_tex is not None:
                    chars = len(main_tex.read_text(encoding="utf-8", errors="replace"))
            except SourceUnpackError:
                chars = 0
    if chars == 0:
        pdf_bytes = await engine._fetch_pdf(arxiv_id)
        blocks = await asyncio.to_thread(extract_text, pdf_bytes)
        chars = sum(len(str(b.get("text", ""))) for b in blocks)

    tokens = max(1, int(chars / TOKENS_PER_CHAR))
    response = EstimateCostResponse(
        model_id=model_id,
        arxiv_id=arxiv_id,
        estimated_input_tokens=tokens,
        estimated_output_tokens=tokens,
    )
    if not await provider.check_availability(model_id):
        response.message = "Model is not available"
        return response
    cost = provider.estimate_cost(tokens, tokens, model_id)
    if cost is None:
        response.message = "Prices are not configured for this model; estimation unavailable"
        return response
    response.estimated_cost = round(cost, 6)
    response.cost_estimation_available = True
    return response
