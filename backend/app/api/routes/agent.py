"""Research Agent endpoints: SSE chat + session history. Contract: docs/API_CONTRACTS.md."""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.db.models.search import AgentMessage, SearchSession
from app.research_agent.agent import run_agent_chat
from app.schemas.agent import (
    AgentChatRequest,
    AgentMessage as AgentMessageSchema,
    AgentSessionListResponse,
    AgentSessionSchema,
    AgentSessionSummary,
)

router = APIRouter(prefix="/api", tags=["agent"])
logger = logging.getLogger(__name__)


@router.post("/agent/chat")
async def agent_chat(body: AgentChatRequest, db: AsyncSession = Depends(get_db)) -> StreamingResponse:
    """Chat with the Research Agent; events are streamed as SSE."""
    session: SearchSession | None = None
    if body.session_id:
        session = (
            await db.execute(select(SearchSession).where(SearchSession.id == body.session_id))
        ).scalar_one_or_none()
    if session is None:
        session = SearchSession()
        db.add(session)
        await db.flush()

    async def event_stream() -> AsyncIterator[str]:
        async for event in run_agent_chat(session, db, body):
            data = json.dumps(event["data"], ensure_ascii=False, default=str)
            yield f"event: {event['event']}\ndata: {data}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/agent/sessions", response_model=AgentSessionListResponse)
async def list_sessions(db: AsyncSession = Depends(get_db)) -> AgentSessionListResponse:
    """All chat sessions, newest first, with message counts."""
    rows = (
        await db.execute(
            select(SearchSession, func.count(AgentMessage.id).label("message_count"))
            .outerjoin(AgentMessage, AgentMessage.session_id == SearchSession.id)
            .group_by(SearchSession.id)
            .order_by(SearchSession.updated_at.desc())
        )
    ).all()
    return AgentSessionListResponse(
        sessions=[
            AgentSessionSummary(
                session_id=session.id,
                title=session.title,
                created_at=session.created_at,
                updated_at=session.updated_at,
                message_count=count,
            )
            for session, count in rows
        ]
    )


@router.get("/agent/sessions/{session_id}", response_model=AgentSessionSchema)
async def get_session(session_id: str, db: AsyncSession = Depends(get_db)) -> AgentSessionSchema:
    """One session with its messages ordered by created_at."""
    session = (
        await db.execute(select(SearchSession).where(SearchSession.id == session_id))
    ).scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    messages = (
        await db.execute(
            select(AgentMessage)
            .where(AgentMessage.session_id == session_id)
            .order_by(AgentMessage.created_at)
        )
    ).scalars().all()
    return AgentSessionSchema(
        session_id=session.id,
        title=session.title,
        created_at=session.created_at,
        updated_at=session.updated_at,
        messages=[
            AgentMessageSchema(
                id=m.id,
                role=m.role,
                content=m.content,
                tool_name=m.tool_name,
                created_at=m.created_at,
            )
            for m in messages
        ],
    )
