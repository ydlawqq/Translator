"""FastAPI dependencies shared by all routes."""
from __future__ import annotations

from collections.abc import AsyncGenerator

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.base import SessionLocal
from app.db.models.common import User

DEFAULT_USER_ID = "00000000-0000-4000-8000-000000000001"


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session


async def get_current_user(db: AsyncSession = Depends(get_db)) -> User:
    """Single-user MVP: ensure and return the default user."""
    from sqlalchemy import select

    result = await db.execute(select(User).where(User.id == DEFAULT_USER_ID))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(id=DEFAULT_USER_ID)
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return user


def get_app_settings() -> Settings:
    return get_settings()
