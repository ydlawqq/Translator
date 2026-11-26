"""API tests for the Research Agent endpoints (SSE chat + sessions)."""
from __future__ import annotations

import json

import pytest

from app.arxiv import interfaces as arxiv_interfaces
from app.core.config import get_settings
from app.research_agent import agent as agent_module
from app.llm.openai_compat import ToolCall
from tests.test_research_agent import FakeArxivClient, ScriptedLLM, make_paper

SCRIPTS = [
    [
        {"type": "delta", "content": "Ищу статьи"},
        {
            "type": "tool_calls",
            "tool_calls": [ToolCall(id="call1", name="search_arxiv", arguments='{"query": "LLM"}')],
        },
        {"type": "done", "finish_reason": "tool_calls", "usage": {}},
    ],
    [
        {"type": "delta", "content": "Нашёл статьи"},
        {"type": "done", "finish_reason": "stop", "usage": {}},
    ],
    [
        {"type": "delta", "content": "Продолжаем"},
        {"type": "done", "finish_reason": "stop", "usage": {}},
    ],
]


def parse_sse(text: str) -> list[tuple[str, dict]]:
    """Parse the wire format: `event: <name>\\ndata: <json single line>\\n\\n` blocks."""
    events: list[tuple[str, dict]] = []
    for block in text.split("\n\n"):
        lines = block.strip().splitlines()
        if not lines:
            continue
        event = next(line[len("event: "):] for line in lines if line.startswith("event: "))
        data_line = next(line[len("data: "):] for line in lines if line.startswith("data: "))
        assert "\n" not in data_line
        events.append((event, json.loads(data_line)))
    return events


@pytest.fixture
def configured_llm(monkeypatch) -> tuple[ScriptedLLM, FakeArxivClient]:
    settings = get_settings()
    monkeypatch.setattr(settings, "research_llm_model", "test-model")
    monkeypatch.setattr(settings, "research_llm_api_key", "test-key-123")
    monkeypatch.setattr(settings, "research_agent_timeout", 30)
    fake_client = FakeArxivClient([make_paper(1)])
    monkeypatch.setattr(arxiv_interfaces, "get_arxiv_client", lambda: fake_client)
    llm = ScriptedLLM(SCRIPTS)
    monkeypatch.setattr(agent_module, "build_llm_client", lambda: llm)
    return llm, fake_client


async def test_agent_chat_sse_stream(api_client, configured_llm) -> None:
    response = await api_client.post(
        "/api/agent/chat", json={"session_id": None, "message": "Найди статьи про LLM"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    events = parse_sse(response.text)
    names = [name for name, _data in events]
    assert names == ["session", "delta", "tool", "results", "tool", "delta", "done"]

    session_event = events[0][1]
    assert session_event["session_id"]
    assert events[1][1] == {"content": "Ищу статьи"}
    assert events[2][1]["status"] == "running"
    assert events[2][1]["tool"] == "search_arxiv"
    results = events[3][1]
    assert results["query"] == "LLM"
    assert results["total"] == 1
    assert results["papers"][0]["arxiv_id"] == "2401.00001v1"
    assert events[4][1]["status"] == "done"
    assert events[5][1] == {"content": "Нашёл статьи"}
    assert events[6][1]["session_id"] == session_event["session_id"]
    assert events[6][1]["message_id"]
    return session_event["session_id"]


async def test_agent_sessions_endpoints(api_client, configured_llm) -> None:
    session_id = await test_agent_chat_sse_stream(api_client, configured_llm)

    listing = await api_client.get("/api/agent/sessions")
    assert listing.status_code == 200
    sessions = listing.json()["sessions"]
    assert len(sessions) == 1
    assert sessions[0]["session_id"] == session_id
    assert sessions[0]["message_count"] == 4
    assert sessions[0]["title"].startswith("Найди статьи")

    detail = await api_client.get(f"/api/agent/sessions/{session_id}")
    assert detail.status_code == 200
    payload = detail.json()
    assert [message["role"] for message in payload["messages"]] == [
        "user",
        "assistant",
        "tool",
        "assistant",
    ]
    assert payload["messages"][-1]["content"] == "Нашёл статьи"

    missing = await api_client.get("/api/agent/sessions/00000000-0000-4000-8000-ffffffffffff")
    assert missing.status_code == 404


async def test_agent_chat_continues_existing_session(api_client, configured_llm) -> None:
    first = await api_client.post(
        "/api/agent/chat", json={"session_id": None, "message": "Найди статьи про LLM"}
    )
    session_id = json.loads(
        [b for b in first.text.split("\n\n") if b.startswith("event: session")][0]
        .split("data: ")[1]
    )["session_id"]

    second = await api_client.post(
        "/api/agent/chat", json={"session_id": session_id, "message": "А теперь новее"}
    )
    assert second.status_code == 200
    events = parse_sse(second.text)
    assert events[0][0] == "session"
    assert events[0][1]["session_id"] == session_id

    listing = await api_client.get("/api/agent/sessions")
    assert listing.json()["sessions"][0]["message_count"] == 6


async def test_agent_chat_not_configured(api_client, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "research_llm_model", "")
    monkeypatch.setattr(settings, "research_llm_api_key", "")
    response = await api_client.post(
        "/api/agent/chat", json={"session_id": None, "message": "Привет"}
    )
    assert response.status_code == 200
    events = parse_sse(response.text)
    assert [name for name, _data in events] == ["session", "error"]
    error = events[1][1]
    assert error["code"] == "research_agent_not_configured"
    assert "RESEARCH_LLM_MODEL" in error["hint"]
