"""User settings endpoints (single-user MVP). Contract: docs/API_CONTRACTS.md."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.db.models.common import DEFAULT_USER_SETTINGS, User, UserSettings
from app.schemas.common import SUPPORTED_LANGUAGES
from app.schemas.history import UserSettingsResponse, UserSettingsSchema

router = APIRouter(prefix="/api", tags=["settings"])
logger = logging.getLogger(__name__)


@router.get("/settings", response_model=UserSettingsResponse)
async def get_user_settings(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserSettingsResponse:
    """Settings of the default user (created with defaults on first read)."""
    row = await _get_or_create_settings(db, user.id)
    return UserSettingsResponse(settings=UserSettingsSchema(**(row.settings or {})))


@router.put("/settings", response_model=UserSettingsResponse)
async def update_user_settings(
    body: UserSettingsSchema,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserSettingsResponse:
    """Validate and store settings; unknown keys are rejected by the schema."""
    if body.default_target_language is not None and body.default_target_language not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported target language: {body.default_target_language}",
        )
    row = await _get_or_create_settings(db, user.id)
    merged = {**DEFAULT_USER_SETTINGS, **(row.settings or {}), **body.model_dump()}
    row.settings = merged
    await db.commit()
    return UserSettingsResponse(settings=UserSettingsSchema(**merged))


async def _get_or_create_settings(db: AsyncSession, user_id: str) -> UserSettings:
    row = (
        await db.execute(select(UserSettings).where(UserSettings.user_id == user_id))
    ).scalar_one_or_none()
    if row is None:
        row = UserSettings(user_id=user_id, settings=dict(DEFAULT_USER_SETTINGS))
        db.add(row)
        await db.commit()
        await db.refresh(row)
        logger.info("Created default settings for user %s", user_id)
    return row
