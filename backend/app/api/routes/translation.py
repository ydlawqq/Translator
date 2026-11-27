# noqa: SIZE_OK — the translation contract surface lives in this one module
# (route ownership boundary); catalogue/tasks/SSE/helpers belong to the same
# contract file that mirrors docs/API_CONTRACTS.md.
"""Translation API routes (docs/API_CONTRACTS.md, sections "Translation").

Covers providers/models/languages/estimate-cost, task lifecycle (create,
list, detail, SSE events, cancel, retry) and result download with
path-traversal-protected storage access.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.arxiv.interfaces import get_arxiv_client
from app.core.storage import StorageError, get_storage
from app.db.models.translation import TranslationResult, TranslationTask
from app.schemas.common import SUPPORTED_LANGUAGES
from app.schemas.translation import (
    EstimateCostRequest,
    EstimateCostResponse,
    LanguagesResponse,
    ModelInfo,
    ModelInfoResponse,
    ModelsResponse,
    ProvidersResponse,
    TranslationCreateRequest,
    TranslationCreateResponse,
    TranslationListResponse,
    TranslationSettings,
    TranslationTaskResponse,
    supported_languages_response,
)
from app.translation.engine import (
    ArxivUnavailableError,
    PaperNotFoundError,
    estimate_document_cost,
)
from app.translation.providers.registry import get_registry
from app.worker import queue as taskqueue
from app.worker.task_state import update_status

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["translation"])

ACTIVE_STATUSES = ("queued", "downloading", "extracting", "processing", "translating", "generating_pdf")
TERMINAL_STATUSES = ("completed", "failed", "cancelled")
EVENT_HEARTBEAT_SECONDS = 15.0
LIST_LIMIT = 100


def _validate_language(code: str) -> None:
    if code not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported target language '{code}'. Supported: {', '.join(SUPPORTED_LANGUAGES)}",
        )


def _resolve_provider(model_id: str):
    """(provider, model) or raises 400/503 per the contract."""
    registry = get_registry()
    try:
        provider, _model = registry.resolve_model_id(model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if provider is None:
        provider_id = model_id.split("/", 1)[0]
        raise HTTPException(
            status_code=503,
            detail=f"Translation provider '{provider_id}' is not configured",
        )
    return provider


# ------------------------------------------------------------------ catalogue


@router.get("/translation/languages", response_model=LanguagesResponse)
async def list_languages() -> LanguagesResponse:
    return supported_languages_response()


@router.get("/translation/providers", response_model=ProvidersResponse)
async def list_providers() -> ProvidersResponse:
    return await get_registry().list_providers()


@router.get("/translation/models", response_model=ModelsResponse)
async def list_models(
    provider_id: str | None = Query(default=None),
) -> ModelsResponse:
    models: list[ModelInfo] = await get_registry().list_models(provider_id)
    return ModelsResponse(models=models)


@router.get("/translation/models/{model_id:path}", response_model=ModelInfoResponse)
async def get_model(model_id: str) -> ModelInfo:
    provider = _resolve_provider(model_id)  # 400 malformed / 503 unconfigured
    try:
        info = await provider.get_model_info(model_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if info is None:
        raise HTTPException(status_code=404, detail=f"Model '{model_id}' not found")
    return info


@router.post("/translation/estimate-cost", response_model=EstimateCostResponse)
async def estimate_cost(body: EstimateCostRequest) -> EstimateCostResponse:
    _validate_language(body.target_language)
    provider = _resolve_provider(body.model_id)
    if not await provider.check_availability(body.model_id):
        raise HTTPException(
            status_code=400, detail=f"Model '{body.model_id}' is not available"
        )
    try:
        return await estimate_document_cost(
            provider, body.arxiv_id, body.target_language, body.model_id
        )
    except PaperNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ArxivUnavailableError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ------------------------------------------------------------------ tasks


@router.post(
    "/translations", status_code=202, response_model=TranslationCreateResponse
)
async def create_translation(
    body: TranslationCreateRequest, db: AsyncSession = Depends(get_db)
) -> TranslationCreateResponse:
    _validate_language(body.target_language)
    provider = _resolve_provider(body.model_id)
    if not await provider.check_availability(body.model_id):
        raise HTTPException(
            status_code=503,
            detail=(
                f"Model '{body.model_id}' is not available. "
                "Please select another model — no automatic switching is performed."
            ),
        )

    client = get_arxiv_client()
    try:
        metadata = await client.get_metadata(body.arxiv_id)
    except Exception as exc:  # ArxivError protocol boundary
        raise HTTPException(status_code=502, detail=f"arXiv request failed: {exc}") from exc
    if metadata is None:
        raise HTTPException(
            status_code=404, detail=f"Paper '{body.arxiv_id}' not found on arXiv"
        )

    duplicate = await db.execute(
        select(TranslationTask).where(
            TranslationTask.arxiv_id == body.arxiv_id,
            TranslationTask.target_language == body.target_language,
            TranslationTask.model_id == body.model_id,
            TranslationTask.status.in_(ACTIVE_STATUSES),
        )
    )
    if duplicate.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409,
            detail="An active translation task for this paper, language and model already exists",
        )

    task = TranslationTask(
        arxiv_id=body.arxiv_id,
        paper_title=metadata.title,
        target_language=body.target_language,
        model_id=body.model_id,
        settings=body.settings.model_dump(),
        budget_limit_usd=body.budget_limit_usd,
        status="queued",
        tokens_used={},
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    await taskqueue.enqueue_task(task.id)
    logger.info("Created translation task %s for %s", task.id, body.arxiv_id)
    return TranslationCreateResponse(task_id=task.id, status="queued")


@router.get("/translations", response_model=TranslationListResponse)
async def list_translations(db: AsyncSession = Depends(get_db)) -> TranslationListResponse:
    rows = await db.execute(
        select(TranslationTask).order_by(TranslationTask.created_at.desc()).limit(LIST_LIMIT)
    )
    tasks = rows.scalars().all()
    return TranslationListResponse(
        translations=[await _task_response(db, t) for t in tasks]
    )


@router.get("/translations/{task_id}", response_model=TranslationTaskResponse)
async def get_translation(task_id: str, db: AsyncSession = Depends(get_db)) -> TranslationTaskResponse:
    task = await _get_task(db, task_id)
    return await _task_response(db, task)


@router.get("/translations/{task_id}/events")
async def translation_events(
    task_id: str, db: AsyncSession = Depends(get_db)
) -> Response:
    task = await _get_task(db, task_id)
    return _sse_response(task_id, _event_payload(task))


def _sse_response(task_id: str, snapshot: dict[str, Any]) -> Response:
    from fastapi.responses import StreamingResponse

    return StreamingResponse(
        _event_stream(task_id, snapshot),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _event_payload(task: TranslationTask) -> dict[str, Any]:
    return {
        "task_id": task.id,
        "status": task.status,
        "progress_percent": task.progress_percent,
        "status_message": task.status_message,
    }


async def _event_stream(task_id: str, snapshot: dict[str, Any]) -> AsyncIterator[str]:
    def sse(event: str, payload: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"

    def narrow(event: dict[str, Any]) -> dict[str, Any]:
        return {
            "task_id": task_id,
            "status": event.get("status"),
            "progress_percent": event.get("progress_percent"),
            "status_message": event.get("status_message"),
        }

    yield sse("status", snapshot)
    status = snapshot.get("status")
    if status in TERMINAL_STATUSES:
        yield sse("done" if status == "completed" else "error", snapshot)
        return

    events = taskqueue.subscribe_events(task_id)
    try:
        while True:
            try:
                event = await asyncio.wait_for(
                    anext(events), timeout=EVENT_HEARTBEAT_SECONDS
                )
            except TimeoutError:
                yield ": ping\n\n"
                continue
            except StopAsyncIteration:
                break
            status = event.get("status")
            if not status:
                continue
            payload = narrow(event)
            yield sse("status", payload)
            if status in TERMINAL_STATUSES:
                yield sse("done" if status == "completed" else "error", payload)
                break
    finally:
        await events.aclose()


@router.post("/translations/{task_id}/cancel")
async def cancel_translation(task_id: str, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    task = await _get_task(db, task_id)
    if task.status in TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Task is already {task.status} and cannot be cancelled",
        )
    await taskqueue.request_cancel(task_id)
    # Cancel is terminal immediately: UI must not wait for the worker, and a dead
    # worker must not leave the task spinning in a progress status forever.
    await update_status(db, task_id, "cancelled", status_message="Cancelled by user")
    return {"task_id": task_id, "status": "cancelled", "detail": None}


@router.post(
    "/translations/{task_id}/retry",
    status_code=202,
    response_model=TranslationCreateResponse,
)
async def retry_translation(
    task_id: str, db: AsyncSession = Depends(get_db)
) -> TranslationCreateResponse:
    task = await _get_task(db, task_id)
    if task.status not in ("failed", "cancelled"):
        raise HTTPException(
            status_code=409,
            detail=f"Only failed or cancelled tasks can be retried (current: {task.status})",
        )
    new_task = TranslationTask(
        arxiv_id=task.arxiv_id,
        paper_title=task.paper_title,
        target_language=task.target_language,
        model_id=task.model_id,
        settings=dict(task.settings or {}),
        budget_limit_usd=task.budget_limit_usd,
        status="queued",
        tokens_used={},
    )
    db.add(new_task)
    await db.commit()
    await db.refresh(new_task)
    await taskqueue.enqueue_task(new_task.id)
    logger.info("Retry: created task %s from %s", new_task.id, task_id)
    return TranslationCreateResponse(task_id=new_task.id, status="queued")


@router.get("/translations/{task_id}/download")
async def download_translation(task_id: str, db: AsyncSession = Depends(get_db)) -> Response:
    task = await _get_task(db, task_id)
    result = await _get_result(db, task_id)
    if task.status != "completed" or result is None:
        raise HTTPException(status_code=404, detail="No translated document available")
    storage = get_storage()
    try:
        data = storage.read_bytes(result.file_path.split("/"))
    except (StorageError, OSError) as exc:
        raise HTTPException(status_code=404, detail="Result file not found") from exc
    filename = f"translated_{task.arxiv_id.replace('/', '_')}.pdf"
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ------------------------------------------------------------------ helpers


async def _get_task(db: AsyncSession, task_id: str) -> TranslationTask:
    task = await db.get(TranslationTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Translation task '{task_id}' not found")
    return task


async def _get_result(db: AsyncSession, task_id: str) -> TranslationResult | None:
    rows = await db.execute(
        select(TranslationResult)
        .where(TranslationResult.task_id == task_id)
        .order_by(TranslationResult.created_at.desc())
    )
    return rows.scalars().first()


async def _task_response(db: AsyncSession, task: TranslationTask) -> TranslationTaskResponse:
    result = None
    if task.status == "completed":
        row = await _get_result(db, task.id)
        if row is not None:
            result = {
                "download_url": f"/api/translations/{task.id}/download",
                "file_size": row.file_size,
                "pages": row.pages,
                "mode": row.mode,
            }
    settings = None
    if isinstance(task.settings, dict) and task.settings:
        settings = TranslationSettings.model_validate(task.settings)
    tokens = task.tokens_used or {}
    return TranslationTaskResponse(
        task_id=task.id,
        arxiv_id=task.arxiv_id,
        paper_title=task.paper_title,
        target_language=task.target_language,
        model_id=task.model_id,
        status=task.status,
        status_message=task.status_message,
        progress_percent=task.progress_percent,
        created_at=task.created_at,
        updated_at=task.updated_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
        estimated_cost=task.estimated_cost,
        actual_cost=task.actual_cost,
        tokens_used={
            "prompt_tokens": int(tokens.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(tokens.get("completion_tokens", 0) or 0),
        },
        result=result,
        error=task.error,
        settings=settings,
    )
