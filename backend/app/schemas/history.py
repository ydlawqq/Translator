from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class HistoryItem(BaseModel):
    item_id: str  # "search:<id>" or "translation:<id>"
    type: Literal["search", "translation"]
    title: str
    status: str | None = None
    created_at: datetime
    updated_at: datetime | None = None


class HistoryResponse(BaseModel):
    items: list[HistoryItem]


class UserSettingsSchema(BaseModel):
    default_target_language: str | None = None
    default_translation_model: str | None = None


class UserSettingsResponse(BaseModel):
    settings: UserSettingsSchema
