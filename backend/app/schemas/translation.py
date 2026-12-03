from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.common import SUPPORTED_LANGUAGES

TranslationMode = Literal["auto", "latex", "pdf"]

DEFAULT_MAX_BLOCKS_PER_CALL = 12
DEFAULT_TRANSLATION_CONCURRENCY = 4


class PricingInfo(BaseModel):
    input_per_1m: float  # USD per 1M input tokens
    output_per_1m: float  # USD per 1M output tokens
    currency: str = "USD"


class ProviderInfo(BaseModel):
    id: str
    name: str
    available: bool
    models_count: int = 0
    message: str | None = None


class ProvidersResponse(BaseModel):
    providers: list[ProviderInfo]


class ModelInfo(BaseModel):
    model_id: str  # composite "provider/model_id"
    provider_id: str
    display_name: str
    description: str | None = None
    context_window: int | None = None
    available: bool
    pricing: PricingInfo | None = None
    message: str | None = None


class ModelsResponse(BaseModel):
    models: list[ModelInfo]


class ModelInfoResponse(ModelInfo):
    pass


class EstimateCostRequest(BaseModel):
    model_id: str = Field(examples=["openai/gpt-4o-mini"])
    arxiv_id: str = Field(examples=["2401.12345"])
    target_language: str = Field(default="ru")


class EstimateCostResponse(BaseModel):
    model_id: str
    arxiv_id: str
    estimated_input_tokens: int | None = None
    estimated_output_tokens: int | None = None
    estimated_cost: float | None = None
    currency: str = "USD"
    cost_estimation_available: bool = False
    message: str | None = None


class TranslationSettings(BaseModel):
    mode: TranslationMode = "auto"
    chunk_char_limit: int = Field(default=6000, ge=500, le=24000)
    keep_glossary: bool = True
    max_blocks_per_call: int = Field(default=DEFAULT_MAX_BLOCKS_PER_CALL, ge=1)


class TranslationCreateRequest(BaseModel):
    arxiv_id: str = Field(examples=["2401.12345"])
    target_language: str
    model_id: str = Field(examples=["openai/gpt-4o-mini"])
    settings: TranslationSettings = Field(default_factory=TranslationSettings)
    budget_limit_usd: float | None = Field(default=None, gt=0)


class TranslationCreateResponse(BaseModel):
    task_id: str
    status: str = "queued"
    detail: str | None = None


TaskStatus = Literal[
    "queued",
    "downloading",
    "extracting",
    "processing",
    "translating",
    "generating_pdf",
    "completed",
    "failed",
    "cancelled",
]

STAGE_ORDER: list[str] = [
    "queued",
    "downloading",
    "extracting",
    "processing",
    "translating",
    "generating_pdf",
    "completed",
]


class TranslationResultInfo(BaseModel):
    download_url: str
    file_size: int | None = None
    pages: int | None = None
    mode: TranslationMode | None = None


class TranslationTaskResponse(BaseModel):
    task_id: str
    arxiv_id: str
    paper_title: str | None = None
    target_language: str
    model_id: str
    status: TaskStatus
    status_message: str | None = None
    progress_percent: int = 0
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    estimated_cost: float | None = None
    actual_cost: float | None = None
    tokens_used: dict[str, int] = {}
    result: TranslationResultInfo | None = None
    error: str | None = None
    settings: TranslationSettings | None = None


class TranslationListResponse(BaseModel):
    translations: list[TranslationTaskResponse]


class CancelResponse(BaseModel):
    task_id: str
    status: TaskStatus
    detail: str | None = None


class LanguageInfo(BaseModel):
    code: str
    name: str


class LanguagesResponse(BaseModel):
    languages: list[LanguageInfo]


def supported_languages_response() -> LanguagesResponse:
    return LanguagesResponse(
        languages=[LanguageInfo(code=c, name=n) for c, n in SUPPORTED_LANGUAGES.items()]
    )
