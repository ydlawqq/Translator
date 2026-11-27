from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class AgentChatRequest(BaseModel):
    session_id: str | None = None  # None -> new session
    message: str = Field(min_length=1, max_length=4000)
    fast: bool = False  # disable thinking phase where the provider supports it


class AgentMessage(BaseModel):
    id: str
    role: Literal["user", "assistant", "tool"]
    content: str
    tool_name: str | None = None
    created_at: datetime


class AgentSessionSchema(BaseModel):
    session_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[AgentMessage] = []


class AgentSessionSummary(BaseModel):
    session_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int


class AgentSessionListResponse(BaseModel):
    sessions: list[AgentSessionSummary]
