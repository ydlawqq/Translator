"""Application configuration (env-driven). Shared by API and worker processes."""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.schemas.translation import DEFAULT_TRANSLATION_CONCURRENCY

logger = logging.getLogger(__name__)


class ResearchLLMConfig(BaseModel):
    """Configuration for the Research Agent LLM circuit (independent from translation)."""

    provider: str = "openai_compatible"
    model: str = ""
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"

    @property
    def is_configured(self) -> bool:
        return bool(self.model and self.api_key)


class TranslationProviderConfig(BaseModel):
    """One translation model provider (OpenAI-compatible by default)."""

    id: str
    name: str
    api_key: str = ""
    base_url: str = ""
    models: list[str] = Field(default_factory=list)  # explicit model list; empty -> fetch via /models
    prices: dict[str, tuple[float | None, float | None]] = Field(default_factory=dict)
    extra_body: dict[str, Any] = Field(default_factory=dict)  # merged into every chat request

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url)


class StorageConfig(BaseModel):
    type: str = "local"  # local | s3
    path: Path = Path("./storage")
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Application
    app_env: str = "development"
    app_name: str = "Translator"
    app_port: int = 8000
    frontend_url: str = "http://localhost:3000"
    backend_url: str = "http://localhost:8000"

    # Database / Redis
    database_url: str = "postgresql+asyncpg://transtalor:transtalor@localhost:5432/transtalor"
    redis_url: str = "redis://localhost:6379/0"

    # Research Agent LLM (separate circuit)
    research_llm_provider: str = "openai_compatible"
    research_llm_model: str = ""
    research_llm_api_key: str = ""
    research_llm_base_url: str = "https://api.openai.com/v1"

    # Translation providers: comma separated ids, per-provider settings via prefix
    translation_providers: str = ""
    storage_type: str = "local"
    storage_path: Path = Path("./storage")
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""

    # Worker / task limits
    max_concurrent_translations: int = 1
    translation_concurrency: int = DEFAULT_TRANSLATION_CONCURRENCY
    translation_task_timeout: int = 900  # seconds
    max_parallel_tasks_per_user: int = 3
    arxiv_request_interval: float = 1.0  # min seconds between arXiv HTTP calls
    arxiv_timeout: float = 30.0
    llm_timeout: float = 180.0
    translation_cache_ttl: int = 7 * 24 * 3600
    max_download_size: int = 100 * 1024 * 1024  # 100 MB
    research_agent_max_iterations: int = 8
    research_agent_max_tool_calls: int = 10
    research_agent_timeout: int = 90
    default_search_max_results: int = 10
    max_search_results: int = 50

    @property
    def research_llm(self) -> ResearchLLMConfig:
        return ResearchLLMConfig(
            provider=self.research_llm_provider,
            model=self.research_llm_model,
            api_key=self.research_llm_api_key,
            base_url=self.research_llm_base_url,
        )

    def translation_provider_configs(self) -> list[TranslationProviderConfig]:
        """Parse TRANSLATION_PROVIDER_<ID>_* env variables into provider configs."""
        import os

        configs: list[TranslationProviderConfig] = []
        ids = [x.strip() for x in self.translation_providers.split(",") if x.strip()]
        for pid in ids:
            prefix = f"TRANSLATION_PROVIDER_{pid.upper()}_"
            prices_raw = os.getenv(prefix + "PRICES", "")
            prices: dict[str, tuple[float | None, float | None]] = {}
            for entry in prices_raw.split(";"):
                entry = entry.strip()
                if not entry:
                    continue
                parts = entry.split(":")
                if len(parts) == 3:
                    mid, pin, pout = parts[0].strip(), parts[1].strip(), parts[2].strip()

                    def _f(v: str) -> float | None:
                        try:
                            return float(v)
                        except ValueError:
                            return None

                    prices[mid] = (_f(pin), _f(pout))
            extra_body_raw = os.getenv(prefix + "EXTRA_BODY", "")
            extra_body: dict[str, Any] = {}
            if extra_body_raw.strip():
                try:
                    parsed = json.loads(extra_body_raw)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"{prefix}EXTRA_BODY is not valid JSON: {extra_body_raw!r} ({exc})"
                    ) from exc
                if not isinstance(parsed, dict):
                    raise ValueError(
                        f"{prefix}EXTRA_BODY must be a JSON object, got: {extra_body_raw!r}"
                    )
                extra_body = parsed
            models_raw = os.getenv(prefix + "MODELS", "")
            configs.append(
                TranslationProviderConfig(
                    id=pid,
                    name=os.getenv(prefix + "NAME", pid.replace("-", " ").replace("_", " ").title()),
                    api_key=os.getenv(prefix + "API_KEY", ""),
                    base_url=os.getenv(prefix + "BASE_URL", ""),
                    models=[m.strip() for m in models_raw.split(",") if m.strip()],
                    prices=prices,
                    extra_body=extra_body,
                )
            )
        return configs

    @property
    def storage(self) -> StorageConfig:
        return StorageConfig(
            type=self.storage_type,
            path=self.storage_path,
            s3_endpoint=self.s3_endpoint,
            s3_bucket=self.s3_bucket,
            s3_access_key=self.s3_access_key,
            s3_secret_key=self.s3_secret_key,
        )

    @property
    def cors_origins(self) -> list[str]:
        origins = {self.frontend_url, "http://localhost:3000"}
        return sorted(origins)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    logger.info(
        "Loaded settings: env=%s research_llm_configured=%s translation_providers=%s storage_type=%s",
        settings.app_env,
        settings.research_llm.is_configured,
        settings.translation_providers or "(none)",
        settings.storage_type,
    )
    return settings


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "***"
    return value[:4] + "***" + value[-2:]
