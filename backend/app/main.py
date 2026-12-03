"""Translator backend — FastAPI application entry point.

Two independent AI circuits (instruction.md section 4):
- Research Agent (app/research_agent) — chat, arXiv search, own LLM config
- Translation Engine (app/translation) — document translation, user-selected model

This module only wires routers and middleware; it contains no AI logic.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import all_routers
from app.core.config import get_settings
from app.db.base import dispose_engine, init_db
from app.translation.providers.registry import get_registry
from app.worker.queue import close_redis

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logger.info("Starting %s (env=%s)", settings.app_name, settings.app_env)
    await init_db()
    yield
    await dispose_engine()
    await get_registry().aclose()
    await close_redis()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="AI Research Paper Search & Translation Platform API",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    for router in all_routers:
        app.include_router(router)
    return app


app = create_app()
