"""Tests for the Research Agent loop. LLM and arXiv client are fully scripted."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.arxiv import interfaces as arxiv_interfaces
from app.core.config import get_settings
from app.db.models.search import AgentMessage, Paper, SearchQuery, SearchSession
from app.llm.openai_compat import LLMConnectionError, ToolCall
from app.research_agent import agent as agent_module
from app.research_agent.agent import TOOL_LIMIT_MESSAGE, run_agent_chat
from app.schemas.agent import AgentChatRequest
from app.schemas.common import PaperSchema


def make_paper(index: int = 1) -> PaperSchema:
    return PaperSchema(
        arxiv_id=f"2401.0000{index}v1",
        title=f"Paper {index} about LLM agents",
        authors=["Alice Author"],
        abstract="We study LLM agents and their evaluation.",
        published=datetime(2024, 1, index, tzinfo=timezone.utc),
        categories=["cs.AI"],
        primary_category="cs.AI",
        pdf_url=f"https://arxiv.org/pdf/2401.0000{index}v1",
        abs_url=f"https://arxiv.org/abs/2401.0000{index}",
        version=1,
    )


class ScriptedLLM:
    """Stands in for OpenAICompatibleClient: pops one script per chat_stream call."""

    def __init__(self, scripts: list[list[object]]) -> None:
        self.scripts = list(scripts)
        self.calls: list[dict] = []

    async def chat_stream(self, messages, tools=None, temperature=0.2, max_tokens=None, extra=None):
        self.calls.append(
            {"messages": [dict(m) for m in messages], "tools": tools, "extra": extra}
        )
        for item in self.scripts.pop(0):
            if isinstance(item, Exception):
                raise item
            yield item

    async def aclose(self) -> None:
        return None


class FakeArxivClient:
    """Minimal ArxivClientProtocol stub backed by fixture papers."""

    def __init__(self, papers: list[PaperSchema]) -> None:
        self.papers = papers
        self.search_calls: list[tuple[str, SearchFilters]] = []

    async def search(self, query, filters, page=0):
        from app.schemas.search import SearchFilters

        self.search_calls.append((query, filters))
        return list(self.papers), len(self.papers)

    async def get_metadata(self, arxiv_id):
        return self.papers[0] if arxiv_id.startswith("2401") else None

    async def fetch_pdf(self, arxiv_id):
        return b"%PDF-1.4"

    async def fetch_source(self, arxiv_id):
        return b"tex"

    async def has_source(self, arxiv_id):
        return True


def search_tool_call(query: str, call_id: str = "call1") -> ToolCall:
    return ToolCall(id=call_id, name="search_arxiv", arguments=json.dumps({"query": query}))


@pytest.fixture
def configured(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_llm_model", "test-model")
    monkeypatch.setattr(settings, "research_llm_api_key", "test-key-123")
    monkeypatch.setattr(settings, "research_agent_timeout", 30)
    return settings


async def test_agent_chat_full_flow(db_session: AsyncSession, monkeypatch, configured) -> None:
    papers = [make_paper(1), make_paper(2)]
    fake_client = FakeArxivClient(papers)
    monkeypatch.setattr(arxiv_interfaces, "get_arxiv_client", lambda: fake_client)
    llm = ScriptedLLM(
        [
            [
                {"type": "delta", "content": "Ищу статьи"},
                {"type": "tool_calls", "tool_calls": [search_tool_call("LLM agents")]},
                {"type": "done", "finish_reason": "tool_calls", "usage": {}},
            ],
            [
                {"type": "delta", "content": "Нашёл 2 статьи"},
                {"type": "done", "finish_reason": "stop", "usage": {}},
            ],
        ]
    )
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    request = AgentChatRequest(session_id=session.id, message="Найди статьи про LLM")
    events = [event async for event in run_agent_chat(session, db_session, request)]

    names = [event["event"] for event in events]
    assert names[0] == "session"
    assert names[-1] == "done"
    assert "delta" in names and "tool" in names and "results" in names

    results = next(event for event in events if event["event"] == "results")
    assert results["data"]["query"] == "LLM agents"
    assert results["data"]["total"] == 2
    assert [paper["arxiv_id"] for paper in results["data"]["papers"]] == [
        "2401.00001v1",
        "2401.00002v1",
    ]

    tool_events = [event for event in events if event["event"] == "tool"]
    assert tool_events[0]["data"] == {
        "tool": "search_arxiv",
        "status": "running",
        "detail": '{"query": "LLM agents"}',
    }
    assert tool_events[1]["data"]["status"] == "done"

    done = events[-1]["data"]
    assert done["session_id"] == session.id
    assert done["message_id"]

    # Tool executed against the stubbed arXiv client.
    assert [query for query, _filters in fake_client.search_calls] == ["LLM agents"]
    assert fake_client.search_calls[0][1].max_results == 10

    # DB rows: user + intermediate assistant + tool + final assistant.
    messages = (
        await db_session.execute(select(AgentMessage).order_by(AgentMessage.created_at))
    ).scalars().all()
    roles = [message.role for message in messages]
    assert roles[0] == "user" and roles[-1] == "assistant"
    assert roles.count("tool") == 1
    tool_row = next(message for message in messages if message.role == "tool")
    assert tool_row.tool_name == "search_arxiv"
    assert '"query": "LLM agents"' in tool_row.content

    search_rows = (await db_session.execute(select(SearchQuery))).scalars().all()
    assert len(search_rows) == 1 and search_rows[0].query == "LLM agents"
    paper_rows = (await db_session.execute(select(Paper))).scalars().all()
    assert {row.arxiv_id for row in paper_rows} == {"2401.00001v1", "2401.00002v1"}

    # Second LLM call sees the assistant tool_calls message and the tool result.
    assert [m["role"] for m in llm.calls[1]["messages"]] == ["system", "user", "assistant", "tool"]
    assert session.title.startswith("Найди статьи")


async def test_reasoning_events_streamed_but_not_persisted(
    db_session: AsyncSession, monkeypatch, configured
) -> None:
    papers = [make_paper(1)]
    fake_client = FakeArxivClient(papers)
    monkeypatch.setattr(arxiv_interfaces, "get_arxiv_client", lambda: fake_client)
    llm = ScriptedLLM(
        [
            [
                {"type": "reasoning", "content": "Пользователь ищет статьи"},
                {"type": "reasoning", "content": " про агентов. Вызову поиск."},
                {"type": "tool_calls", "tool_calls": [search_tool_call("LLM agents")]},
                {"type": "done", "finish_reason": "tool_calls", "usage": {}},
            ],
            [
                {"type": "reasoning", "content": "Формулирую ответ."},
                {"type": "delta", "content": "Нашёл 1 статью"},
                {"type": "done", "finish_reason": "stop", "usage": {}},
            ],
        ]
    )
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    events = [
        event
        async for event in run_agent_chat(
            session, db_session, AgentChatRequest(session_id=session.id, message="Найди статьи про LLM")
        )
    ]

    reasoning = [event for event in events if event["event"] == "reasoning"]
    assert "".join(event["data"]["content"] for event in reasoning) == (
        "Пользователь ищет статьи про агентов. Вызову поиск.Формулирую ответ."
    )
    first_delta_index = next(
        i for i, event in enumerate(events) if event["event"] == "delta"
    )
    last_reasoning_before_text = max(
        i
        for i, event in enumerate(events[:first_delta_index])
        if event["event"] == "reasoning"
    )
    assert last_reasoning_before_text < first_delta_index

    stored = (await db_session.execute(select(AgentMessage))).scalars().all()
    assert all("Пользователь ищет" not in (m.content or "") for m in stored)


async def test_fast_mode_sends_thinking_disabled(
    db_session: AsyncSession, monkeypatch, configured
) -> None:
    monkeypatch.setattr(arxiv_interfaces, "get_arxiv_client", lambda: FakeArxivClient([make_paper(1)]))
    llm = ScriptedLLM(
        [
            [{"type": "delta", "content": "Готово"}, {"type": "done", "finish_reason": "stop", "usage": {}}],
        ]
    )
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    request = AgentChatRequest(session_id=session.id, message="Найди статьи", fast=True)
    async for _event in run_agent_chat(session, db_session, request):
        pass

    assert llm.calls[0]["extra"] == {"thinking": {"type": "disabled"}}


async def test_default_mode_sends_no_extra(
    db_session: AsyncSession, monkeypatch, configured
) -> None:
    monkeypatch.setattr(arxiv_interfaces, "get_arxiv_client", lambda: FakeArxivClient([make_paper(1)]))
    llm = ScriptedLLM(
        [
            [{"type": "delta", "content": "Готово"}, {"type": "done", "finish_reason": "stop", "usage": {}}],
        ]
    )
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    request = AgentChatRequest(session_id=session.id, message="Найди статьи")
    async for _event in run_agent_chat(session, db_session, request):
        pass

    assert llm.calls[0]["extra"] is None


async def test_agent_not_configured(db_session: AsyncSession, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "research_llm_model", "")
    monkeypatch.setattr(settings, "research_llm_api_key", "")
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    events = [
        event
        async for event in run_agent_chat(
            session, db_session, AgentChatRequest(message="Привет")
        )
    ]
    assert [event["event"] for event in events] == ["session", "error"]
    error = events[1]["data"]
    assert error["code"] == "research_agent_not_configured"
    assert "RESEARCH_LLM_MODEL" in error["hint"]
    users = (
        await db_session.execute(select(AgentMessage).where(AgentMessage.role == "user"))
    ).scalars().all()
    assert len(users) == 1 and users[0].content == "Привет"


async def test_agent_provider_error(db_session: AsyncSession, monkeypatch, configured) -> None:
    monkeypatch.setattr(
        arxiv_interfaces, "get_arxiv_client", lambda: FakeArxivClient([make_paper(1)])
    )
    llm = ScriptedLLM([[LLMConnectionError("connection refused")]])
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    events = [
        event
        async for event in run_agent_chat(
            session, db_session, AgentChatRequest(message="Найди статьи")
        )
    ]
    assert [event["event"] for event in events] == ["session", "error"]
    error = events[1]["data"]
    assert error["code"] == "provider_error"
    assert "connection refused" in error["message"]
    assert configured.research_llm_api_key not in error["message"]


async def test_agent_timeout(db_session: AsyncSession, monkeypatch, configured) -> None:
    monkeypatch.setattr(
        arxiv_interfaces, "get_arxiv_client", lambda: FakeArxivClient([make_paper(1)])
    )
    monkeypatch.setattr(configured, "research_agent_timeout", 0.05)

    class SlowLLM(ScriptedLLM):
        async def chat_stream(self, messages, tools=None, temperature=0.2, max_tokens=None, extra=None):
            self.calls.append({"messages": messages, "tools": tools, "extra": extra})
            await asyncio.sleep(0.3)
            yield {"type": "delta", "content": "too late"}
            yield {"type": "done", "finish_reason": "stop", "usage": {}}

    monkeypatch.setattr(agent_module, "build_llm_client", lambda: SlowLLM([[{"type": "done"}]]))
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    events = [
        event
        async for event in run_agent_chat(
            session, db_session, AgentChatRequest(message="Найди статьи")
        )
    ]
    assert [event["event"] for event in events] == ["session", "error"]
    assert events[1]["data"]["code"] == "timeout"


async def test_agent_max_tool_calls(db_session: AsyncSession, monkeypatch, configured) -> None:
    monkeypatch.setattr(configured, "research_agent_max_tool_calls", 1)
    monkeypatch.setattr(
        arxiv_interfaces, "get_arxiv_client", lambda: FakeArxivClient([make_paper(1)])
    )
    llm = ScriptedLLM(
        [
            [
                {"type": "delta", "content": "Ищу"},
                {"type": "tool_calls", "tool_calls": [search_tool_call("first query")]},
                {"type": "done", "finish_reason": "tool_calls", "usage": {}},
            ],
            [
                {"type": "tool_calls", "tool_calls": [search_tool_call("second query", "call2")]},
                {"type": "done", "finish_reason": "tool_calls", "usage": {}},
            ],
            [
                {"type": "delta", "content": "Итог по найденному"},
                {"type": "done", "finish_reason": "stop", "usage": {}},
            ],
        ]
    )
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    events = [
        event
        async for event in run_agent_chat(
            session, db_session, AgentChatRequest(message="Найди статьи")
        )
    ]
    assert [event["event"] for event in events][-1] == "done"
    # After the limit, the LLM must be called WITHOUT tools.
    assert llm.calls[1]["tools"] is None
    assert llm.calls[2]["tools"] is None
    # The over-limit tool call receives the limit notice instead of executing;
    # earlier tool results from previous turns stay in the conversation.
    tool_messages = [m for m in llm.calls[2]["messages"] if m["role"] == "tool"]
    assert tool_messages[-1]["content"] == TOOL_LIMIT_MESSAGE
    assert any('"query": "first query"' in m["content"] for m in tool_messages)
    # Only the first tool call really executed and persisted a search.
    search_rows = (await db_session.execute(select(SearchQuery))).scalars().all()
    assert len(search_rows) == 1 and search_rows[0].query == "first query"
    tool_rows = (
        await db_session.execute(select(AgentMessage).where(AgentMessage.role == "tool"))
    ).scalars().all()
    assert len(tool_rows) == 1


async def test_tool_arguments_error_reaches_llm(
    db_session: AsyncSession, monkeypatch, configured
) -> None:
    monkeypatch.setattr(
        arxiv_interfaces, "get_arxiv_client", lambda: FakeArxivClient([make_paper(1)])
    )
    llm = ScriptedLLM(
        [
            [
                {"type": "tool_calls", "tool_calls": [ToolCall(id="c1", name="search_arxiv", arguments="not json")]},
                {"type": "done", "finish_reason": "tool_calls", "usage": {}},
            ],
            [
                {"type": "delta", "content": "Попробую иначе"},
                {"type": "done", "finish_reason": "stop", "usage": {}},
            ],
        ]
    )
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    session = SearchSession()
    db_session.add(session)
    await db_session.flush()

    events = [
        event
        async for event in run_agent_chat(
            session, db_session, AgentChatRequest(message="Найди статьи")
        )
    ]
    assert [event["event"] for event in events][-1] == "done"
    tool_result = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert "error" in tool_result["content"]
    search_rows = (await db_session.execute(select(SearchQuery))).scalars().all()
    assert search_rows == []
