"""Research Agent chat loop: LLM tool-calling over arXiv, streamed as events.

`run_agent_chat` yields event dicts exactly per docs/API_CONTRACTS.md:
{"event": "session"|"delta"|"tool"|"results"|"done"|"error", "data": {...}}.
The route layer serializes them to SSE. LLM access goes through
OpenAICompatibleClient configured from settings.research_llm (independent
circuit, instruction.md section 4.1); when it is not configured the agent
reports a configuration error instead of faking responses.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.arxiv import interfaces
from app.core.config import get_settings
from app.db.models.search import AgentMessage, SearchSession
from app.llm.openai_compat import (
    LLMConfig,
    LLMError,
    OpenAICompatibleClient,
    ToolCall,
)
from app.research_agent.tools import TOOL_SCHEMAS, execute_tool
from app.schemas.agent import AgentChatRequest

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Ты — научный исследовательский ассистент платформы Translator. "
    "Ты понимаешь естественно-языковые запросы, извлекаешь поисковый интент, "
    "формируешь запросы к arXiv, ранжируешь результаты и кратко объясняешь, "
    "почему они релевантны.\n"
    "Правила:\n"
    "- Для поиска статей ВСЕГДА используй инструмент search_arxiv; "
    "никогда не выдумывай статьи, arXiv ID или ссылки.\n"
    "- Уточняй запрос фильтрами (категории, даты, авторы), когда это уместно.\n"
    "- Для деталей конкретной статьи используй get_paper_metadata или summarize_paper.\n"
    "- Отвечай на языке пользователя, кратко и по делу; указывай arXiv ID найденных статей."
)

MAX_TITLE_LEN = 60
_DEFAULT_TITLES = ("", "New session")
TOOL_LIMIT_MESSAGE = (
    "Достигнут лимит вызовов инструментов. "
    "Ответь кратко на основе уже полученной информации, не вызывая инструменты."
)
ITERATION_LIMIT_MESSAGE = (
    "Достигнут лимит итераций агента — завершаю ответ по уже собранным данным."
)


def build_llm_client() -> OpenAICompatibleClient:
    """Construct the research LLM client from settings (test seam)."""
    settings = get_settings()
    research = settings.research_llm
    return OpenAICompatibleClient(
        LLMConfig(
            api_key=research.api_key,
            base_url=research.base_url,
            model=research.model,
            timeout=settings.llm_timeout,
        )
    )


async def run_agent_chat(
    session: SearchSession, db: AsyncSession, request: AgentChatRequest
) -> AsyncIterator[dict]:
    """Run one agent chat turn, yielding contract event dicts."""
    settings = get_settings()

    db.add(AgentMessage(session_id=session.id, role="user", content=request.message))
    if session.title in _DEFAULT_TITLES:
        session.title = request.message.strip()[:MAX_TITLE_LEN]
    await db.commit()
    yield {"event": "session", "data": {"session_id": session.id, "title": session.title}}

    if not settings.research_llm.is_configured:
        logger.info("Research agent requested but not configured")
        yield {
            "event": "error",
            "data": {
                "code": "research_agent_not_configured",
                "message": "Research Agent не настроен: не заданы модель и API-ключ LLM.",
                "hint": "Заполните RESEARCH_LLM_MODEL и RESEARCH_LLM_API_KEY в .env",
            },
        }
        return

    llm = build_llm_client()
    try:
        history = (
            await db.execute(
                select(AgentMessage)
                .where(AgentMessage.session_id == session.id)
                .order_by(AgentMessage.created_at)
            )
        ).scalars().all()
        # Tool messages are dropped from replay: standalone tool messages are
        # invalid without their assistant tool_calls counterpart.
        messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend(
            {"role": msg.role, "content": msg.content}
            for msg in history
            if msg.role in ("user", "assistant")
        )

        tool_calls_used = 0
        async with asyncio.timeout(settings.research_agent_timeout):
            for _iteration in range(max(1, settings.research_agent_max_iterations)):
                content_parts: list[str] = []
                pending_calls: list[ToolCall] | None = None
                allow_tools = tool_calls_used < settings.research_agent_max_tool_calls
                # Vendor-specific flag; OpenAI-style providers ignore unknown fields.
                extra = (
                    {"thinking": {"type": "disabled"}} if request.fast else None
                )
                async for event in llm.chat_stream(
                    messages,
                    tools=TOOL_SCHEMAS if allow_tools else None,
                    extra=extra,
                ):
                    if event["type"] == "delta":
                        content_parts.append(event["content"])
                        yield {"event": "delta", "data": {"content": event["content"]}}
                    elif event["type"] == "reasoning":
                        yield {"event": "reasoning", "data": {"content": event["content"]}}
                    elif event["type"] == "tool_calls":
                        pending_calls = event["tool_calls"]

                content = "".join(content_parts)
                if pending_calls is None:
                    message = AgentMessage(session_id=session.id, role="assistant", content=content)
                    db.add(message)
                    await db.commit()
                    yield {"event": "done", "data": {"session_id": session.id, "message_id": message.id}}
                    return

                messages.append(_assistant_tool_call_message(content, pending_calls))
                if content:
                    db.add(AgentMessage(session_id=session.id, role="assistant", content=content))
                    await db.commit()

                for call in pending_calls:
                    tool_calls_used += 1
                    if tool_calls_used > settings.research_agent_max_tool_calls:
                        result_text = TOOL_LIMIT_MESSAGE
                    else:
                        yield {
                            "event": "tool",
                            "data": {"tool": call.name, "status": "running", "detail": _short(call.arguments)},
                        }
                        outcome = await execute_tool(
                            call.name, call.arguments, interfaces.get_arxiv_client(), db
                        )
                        result_text = outcome.llm_content
                        if outcome.papers:
                            yield {
                                "event": "results",
                                "data": {
                                    "papers": [paper.model_dump(mode="json") for paper in outcome.papers],
                                    "query": outcome.query,
                                    "total": outcome.total,
                                },
                            }
                        yield {
                            "event": "tool",
                            "data": {"tool": call.name, "status": "done", "detail": _short(result_text)},
                        }
                        db.add(
                            AgentMessage(
                                session_id=session.id, role="tool", content=result_text, tool_name=call.name
                            )
                        )
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": result_text})
                await db.commit()

            # Iteration limit reached: close politely with a short text.
            yield {"event": "delta", "data": {"content": ITERATION_LIMIT_MESSAGE}}
            message = AgentMessage(session_id=session.id, role="assistant", content=ITERATION_LIMIT_MESSAGE)
            db.add(message)
            await db.commit()
            yield {"event": "done", "data": {"session_id": session.id, "message_id": message.id}}
    except TimeoutError:
        logger.warning("Research agent timeout (session %s)", session.id)
        yield {
            "event": "error",
            "data": {
                "code": "timeout",
                "message": "Превышено время выполнения агента.",
                "hint": "Попробуйте упростить запрос.",
            },
        }
    except (LLMError, httpx.HTTPError) as exc:
        logger.warning("Research agent LLM failure: %s", exc)
        research = settings.research_llm
        yield {
            "event": "error",
            "data": {
                "code": "provider_error",
                "message": f"Ошибка LLM-провайдера: {_redact(str(exc), research.api_key)[:300]}",
                "hint": "Проверьте настройки RESEARCH_LLM_* и доступность провайдера.",
            },
        }
    finally:
        await llm.aclose()


def _assistant_tool_call_message(content: str, calls: list[ToolCall]) -> dict:
    """Assistant message carrying tool_calls (required protocol shape)."""
    return {
        "role": "assistant",
        "content": content or None,
        "tool_calls": [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
            for call in calls
        ],
    }


def _short(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text
