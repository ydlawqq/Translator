"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  CircleCheck,
  Loader2,
  SendHorizontal,
  Sparkles,
  Square,
  TriangleAlert,
  Wrench,
} from "lucide-react";
import { toast } from "sonner";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { ArticleCard } from "@/components/workspace/article-card";
import { Markdown } from "@/components/workspace/markdown";
import { getErrorMessage } from "@/hooks/use-api";
import {
  api,
  consumeSSEStream,
  type AgentDeltaEvent,
  type AgentErrorEvent,
  type AgentReasoningEvent,
  type AgentResultsEvent,
  type AgentSessionEvent,
  type AgentToolEvent,
  type Paper,
} from "@/lib/api";

// ---------------------------------------------------------------------------
// Local message model
// ---------------------------------------------------------------------------

type AssistantPart =
  | { id: string; kind: "text"; text: string }
  | {
      id: string;
      kind: "tool";
      tool: string;
      status: "running" | "done";
      detail: string | null;
    }
  | { id: string; kind: "papers"; papers: Paper[] };

type ChatMessage =
  | { kind: "user"; id: string; content: string }
  | {
      kind: "assistant";
      id: string;
      reasoning: string;
      parts: AssistantPart[];
      error: AgentErrorEvent | null;
      interrupted: boolean;
    }
  | { kind: "tool"; id: string; content: string; toolName: string | null };

function toolSearchId(content: string): string | null {
  try {
    const parsed = JSON.parse(content) as { search_id?: string };
    return parsed.search_id ?? null;
  } catch {
    return null;
  }
}

function toolDoneLabel(tool: string): string {
  const running = toolRunningLabel(tool).replace(/…$/, "");
  return `${running} — готово`;
}

function toolSummary(content: string): string {
  try {
    const parsed = JSON.parse(content) as { papers?: unknown[]; total?: number; arxiv_id?: string; title?: string };
    if (Array.isArray(parsed.papers)) {
      const total = typeof parsed.total === "number" ? parsed.total : parsed.papers.length;
      return `Найдено публикаций: ${total}`;
    }
    if (parsed.arxiv_id) {
      return `Статья ${parsed.arxiv_id}`;
    }
    if (parsed.title) {
      return parsed.title;
    }
  } catch {
    // not JSON — fall through to plain text
  }
  return content.length > 120 ? `${content.slice(0, 120)}…` : content;
}

const EXAMPLE_QUERIES = [
  "Найди статьи про Large Language Models",
  "Что нового в диффузионных моделях за 2025 год?",
  "Обзоры по RLHF и выравниванию LLM",
  "Методы ускорения инференса трансформеров",
];

const TOOL_RUNNING_LABELS: Record<string, string> = {
  search_arxiv: "Ищу публикации на arXiv…",
  search: "Ищу публикации на arXiv…",
  get_paper_details: "Загружаю метаданные статьи…",
  fetch_paper: "Загружаю статью…",
};

function toolRunningLabel(tool: string): string {
  return TOOL_RUNNING_LABELS[tool] ?? `Вызываю инструмент «${tool}»…`;
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export interface ChatPanelProps {
  session: { id: string | null; title: string | null };
  /** Increments when a historical session should be loaded into the chat. */
  sessionToken: number;
  /** Increments when the chat should reset to the landing state. */
  resetToken: number;
  onSessionChanged: (sessionId: string, title: string | null) => void;
  /** Refresh the sessions list in the sidebar (after each chat turn). */
  onSessionsRefresh: () => void;
  onOpenPaper: (paper: Paper) => void;
}

export function ChatPanel({
  session,
  sessionToken,
  resetToken,
  onSessionChanged,
  onSessionsRefresh,
  onOpenPaper,
}: ChatPanelProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streamingId, setStreamingId] = useState<string | null>(null);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [fast, setFast] = useState(false);
  const fastRef = useRef(false);
  useEffect(() => {
    const stored = localStorage.getItem("agentFast") === "1";
    setFast(stored);
    fastRef.current = stored;
  }, []);
  const toggleFast = useCallback(() => {
    setFast((prev) => {
      const next = !prev;
      fastRef.current = next;
      localStorage.setItem("agentFast", next ? "1" : "0");
      return next;
    });
  }, []);
  const sessionRef = useRef(session);
  sessionRef.current = session;
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);

  // Reset to landing state.
  useEffect(() => {
    if (resetToken === 0) return;
    abortRef.current?.abort();
    setMessages([]);
    setStreamingId(null);
    setInput("");
    stickToBottomRef.current = true;
  }, [resetToken]);

  // Load a historical session from the sidebar.
  useEffect(() => {
    if (sessionToken === 0) return;
    const id = sessionRef.current.id;
    if (!id) return;
    let cancelled = false;
    setLoadingHistory(true);
    api
      .getAgentSession(id)
      .then(async (detail) => {
        if (cancelled) return;
        const mapped: ChatMessage[] = detail.messages.map((m) =>
          m.role === "user"
            ? { kind: "user" as const, id: m.id, content: m.content }
            : m.role === "tool"
              ? {
                  kind: "tool" as const,
                  id: m.id,
                  content: m.content,
                  toolName: m.tool_name,
                }
              : {
                  kind: "assistant" as const,
                  id: m.id,
                  reasoning: "",
                  parts: m.content
                    ? [
                        {
                          id: crypto.randomUUID(),
                          kind: "text" as const,
                          text: m.content,
                        },
                      ]
                    : [],
                  error: null,
                  interrupted: false,
                }
        );
        setMessages(mapped);
        stickToBottomRef.current = true;

        const searchIds: string[] = [];
        for (const m of detail.messages) {
          if (m.role !== "tool") continue;
          try {
            const parsed = JSON.parse(m.content) as { search_id?: string };
            if (parsed.search_id) searchIds.push(parsed.search_id);
          } catch {
            continue;
          }
        }
        if (searchIds.length === 0) return;
        const results = await Promise.allSettled(searchIds.map((sid) => api.getSearch(sid)));
        if (cancelled) return;
        setMessages((prev) => {
          const next = [...prev];
          results.forEach((r) => {
            if (r.status !== "fulfilled") return;
            const idx = next.findIndex(
              (msg) =>
                msg.kind === "tool" &&
                toolSearchId(msg.content) === r.value.search_id
            );
            if (idx < 0) return;
            for (let j = idx + 1; j < next.length; j++) {
              const msg = next[j];
              if (msg.kind === "assistant") {
                // The results arrived before this answer was generated, so the
                // papers parts go before its text; repeated searches stack in order.
                let insertAt = 0;
                while (
                  insertAt < msg.parts.length &&
                  msg.parts[insertAt].kind === "papers"
                ) {
                  insertAt++;
                }
                const parts = [...msg.parts];
                parts.splice(insertAt, 0, {
                  id: crypto.randomUUID(),
                  kind: "papers",
                  papers: r.value.papers,
                });
                next[j] = { ...msg, parts };
                break;
              }
            }
          });
          return next;
        });
      })
      .catch((e: unknown) => toast.error(getErrorMessage(e)))
      .finally(() => {
        if (!cancelled) setLoadingHistory(false);
      });
    return () => {
      cancelled = true;
    };
  }, [sessionToken]);

  // Auto-scroll while pinned to bottom.
  useEffect(() => {
    const el = scrollRef.current;
    if (el && stickToBottomRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages, streamingId, loadingHistory]);

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    stickToBottomRef.current =
      el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  }, []);

  const updateAssistant = useCallback(
    (id: string, fn: (m: Extract<ChatMessage, { kind: "assistant" }>) => ChatMessage) => {
      setMessages((prev) =>
        prev.map((m) => (m.kind === "assistant" && m.id === id ? fn(m) : m))
      );
    },
    []
  );

  const streaming = streamingId !== null;

  const handleSend = useCallback(
    async (raw: string) => {
      const text = raw.trim();
      if (!text || streamingId) return;
      setInput("");
      stickToBottomRef.current = true;
      if (textareaRef.current) textareaRef.current.style.height = "auto";

      const userId = crypto.randomUUID();
      const assistantId = crypto.randomUUID();
      setMessages((prev) => [
        ...prev,
        { kind: "user", id: userId, content: text },
        {
          kind: "assistant",
          id: assistantId,
          reasoning: "",
          parts: [],
          error: null,
          interrupted: false,
        },
      ]);
      setStreamingId(assistantId);

      const controller = new AbortController();
      abortRef.current = controller;

      // Deltas arrive in network bursts; painting every token re-renders the
      // whole markdown tree, so text is buffered and flushed at a fixed rate.
      let pendingText = "";
      let pendingReasoning = "";
      const flushBuffered = () => {
        if (!pendingText && !pendingReasoning) return;
        const addText = pendingText;
        const addReasoning = pendingReasoning;
        pendingText = "";
        pendingReasoning = "";
        updateAssistant(assistantId, (m) => {
          let parts = m.parts;
          if (addText) {
            const last = m.parts[m.parts.length - 1];
            if (last && last.kind === "text") {
              const appended = [...m.parts];
              appended[appended.length - 1] = {
                ...last,
                text: last.text + addText,
              };
              parts = appended;
            } else {
              parts = [
                ...m.parts,
                { id: crypto.randomUUID(), kind: "text", text: addText },
              ];
            }
          }
          return {
            ...m,
            parts,
            reasoning: addReasoning ? m.reasoning + addReasoning : m.reasoning,
          };
        });
      };
      const flushTimer = window.setInterval(flushBuffered, 100);

      try {
        const response = await api.agentChat(
          {
            session_id: sessionRef.current.id,
            message: text,
            fast: fastRef.current,
          },
          controller.signal
        );
        await consumeSSEStream(
          response,
          (evt) => {
            let data: unknown = null;
            if (evt.data) {
              try {
                data = JSON.parse(evt.data);
              } catch {
                return;
              }
            }
            switch (evt.event) {
              case "session": {
                const d = data as AgentSessionEvent;
                if (d?.session_id) onSessionChanged(d.session_id, d.title ?? null);
                break;
              }
              case "reasoning": {
                const d = data as AgentReasoningEvent;
                if (d?.content) pendingReasoning += d.content;
                break;
              }
              case "delta": {
                const d = data as AgentDeltaEvent;
                if (d?.content) pendingText += d.content;
                break;
              }
              case "tool": {
                const d = data as AgentToolEvent;
                flushBuffered();
                updateAssistant(assistantId, (m) => {
                  const parts = [...m.parts];
                  let idx = -1;
                  if (d.status === "done") {
                    for (let i = parts.length - 1; i >= 0; i--) {
                      const p = parts[i];
                      if (
                        p.kind === "tool" &&
                        p.status === "running" &&
                        p.tool === d.tool
                      ) {
                        idx = i;
                        break;
                      }
                    }
                  }
                  const part: AssistantPart = {
                    id: crypto.randomUUID(),
                    kind: "tool",
                    tool: d.tool,
                    status: d.status,
                    detail: d.detail ?? null,
                  };
                  if (idx >= 0) parts[idx] = part;
                  else parts.push(part);
                  return { ...m, parts };
                });
                break;
              }
              case "results": {
                const d = data as AgentResultsEvent;
                if (d?.papers?.length) {
                  flushBuffered();
                  updateAssistant(assistantId, (m) => ({
                    ...m,
                    parts: [
                      ...m.parts,
                      {
                        id: crypto.randomUUID(),
                        kind: "papers",
                        papers: d.papers,
                      },
                    ],
                  }));
                }
                break;
              }
              case "error": {
                const d = data as AgentErrorEvent;
                flushBuffered();
                updateAssistant(assistantId, (m) => ({
                  ...m,
                  error: {
                    code: d.code ?? "unknown",
                    message: d.message ?? "Неизвестная ошибка",
                    hint: d.hint ?? null,
                  },
                }));
                break;
              }
              case "done":
                break;
              default:
                break;
            }
          },
          controller.signal
        );
      } catch (e: unknown) {
        if (!controller.signal.aborted) {
          updateAssistant(assistantId, (m) => ({
            ...m,
            error: {
              code: "network_error",
              message: getErrorMessage(e),
              hint: null,
            },
          }));
        } else {
          updateAssistant(assistantId, (m) => ({ ...m, interrupted: true }));
        }
      } finally {
        window.clearInterval(flushTimer);
        flushBuffered();
        abortRef.current = null;
        setStreamingId(null);
        onSessionsRefresh();
      }
    },
    [streamingId, updateAssistant, onSessionChanged, onSessionsRefresh]
  );

  const handleStop = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void handleSend(input);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void handleSend(input);
  };

  const showLanding =
    messages.length === 0 && !streaming && !loadingHistory;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className="min-h-0 flex-1 overflow-y-auto"
      >
        <div className="mx-auto w-full max-w-3xl px-4 py-6 sm:px-6">
          {loadingHistory ? (
            <div className="space-y-4">
              <Skeleton className="ml-auto h-10 w-2/3 rounded-xl" />
              <Skeleton className="h-24 w-full rounded-xl" />
              <Skeleton className="h-24 w-full rounded-xl" />
            </div>
          ) : showLanding ? (
            <LandingState
              disabled={streaming}
              onPick={(q) => void handleSend(q)}
            />
          ) : (
            <div className="flex flex-col gap-6">
              {messages.map((m) =>
                m.kind === "user" ? (
                  <div key={m.id} className="flex justify-end">
                    <div className="max-w-[85%] rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-sm text-primary-foreground whitespace-pre-wrap break-words">
                      {m.content}
                    </div>
                  </div>
                ) : m.kind === "tool" ? (
                  <div
                    key={m.id}
                    className="flex items-center gap-2 text-xs text-muted-foreground"
                  >
                    <Wrench className="size-3.5 shrink-0" />
                    <span className="truncate">
                      {toolSummary(m.content)}
                    </span>
                  </div>
                ) : (
                  <AssistantMessageView
                    key={m.id}
                    message={m}
                    streaming={streamingId === m.id}
                    onOpenPaper={onOpenPaper}
                  />
                )
              )}
            </div>
          )}
        </div>
      </div>

      <div className="border-t bg-background">
        <form onSubmit={handleSubmit} className="mx-auto w-full max-w-3xl px-4 py-3 sm:px-6">
          <div className="flex items-end gap-2">
            <Textarea
              ref={textareaRef}
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                e.target.style.height = "auto";
                e.target.style.height = `${Math.min(e.target.scrollHeight, 200)}px`;
              }}
              onKeyDown={handleKeyDown}
              placeholder="Опишите, какие статьи вы ищете…"
              rows={1}
              maxLength={4000}
              disabled={loadingHistory}
              className="max-h-50 min-h-9 flex-1 resize-none py-2"
              aria-label="Сообщение исследовательскому агенту"
            />
            {streaming ? (
              <Button
                type="button"
                variant="outline"
                size="icon"
                onClick={handleStop}
                aria-label="Остановить генерацию"
                className="shrink-0"
              >
                <Square />
              </Button>
            ) : (
              <Button
                type="submit"
                size="icon"
                disabled={!input.trim() || loadingHistory}
                aria-label="Отправить сообщение"
                className="shrink-0"
              >
                <SendHorizontal />
              </Button>
            )}
          </div>
          <div className="mt-1.5 flex items-center justify-between gap-2">
            <p className="text-[11px] text-muted-foreground">
              Enter — отправить, Shift+Enter — новая строка
            </p>
            <label
              className="flex cursor-pointer select-none items-center gap-1.5 text-[11px] text-muted-foreground"
              title="Без фазы размышлений модели — текст начинается почти сразу"
            >
              <input
                type="checkbox"
                checked={fast}
                onChange={toggleFast}
                className="size-3.5 accent-foreground/70"
              />
              Быстрый ответ
            </label>
          </div>
        </form>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Pieces
// ---------------------------------------------------------------------------

function LandingState({
  disabled,
  onPick,
}: {
  disabled: boolean;
  onPick: (query: string) => void;
}) {
  return (
    <div className="flex flex-col items-center justify-center py-16 text-center">
      <div className="flex size-12 items-center justify-center rounded-2xl bg-muted">
        <Sparkles className="size-6 text-muted-foreground" />
      </div>
      <h2 className="mt-5 text-2xl font-semibold tracking-tight">
        Что искать сегодня?
      </h2>
      <p className="mt-2 max-w-md text-sm text-muted-foreground">
        Опишите тему — агент найдёт релевантные публикации на arXiv,
        покажет карточки статей и поможет подготовить их к переводу.
      </p>
      <div className="mt-8 flex w-full max-w-xl flex-col items-stretch gap-2">
        {EXAMPLE_QUERIES.map((q) => (
          <button
            key={q}
            type="button"
            disabled={disabled}
            onClick={() => onPick(q)}
            className="rounded-xl border bg-card px-4 py-2.5 text-left text-sm text-foreground/80 transition-colors hover:border-foreground/20 hover:bg-muted/50 disabled:pointer-events-none disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-ring"
          >
            {q}
          </button>
        ))}
      </div>
    </div>
  );
}

function AssistantMessageView({
  message,
  streaming,
  onOpenPaper,
}: {
  message: Extract<ChatMessage, { kind: "assistant" }>;
  streaming: boolean;
  onOpenPaper: (paper: Paper) => void;
}) {
  const hasBody =
    message.parts.length > 0 ||
    message.reasoning.length > 0 ||
    message.error ||
    message.interrupted;

  if (!hasBody) {
    return (
      <div className="flex items-center gap-2 text-muted-foreground">
        <Loader2 className="size-4 animate-spin" />
        <span className="text-sm">Думаю…</span>
      </div>
    );
  }

  const hasVisibleText = message.parts.some(
    (p) => p.kind === "text" && p.text.length > 0
  );
  const lastPart = message.parts[message.parts.length - 1];
  const showCursor =
    streaming && lastPart?.kind === "text" && lastPart.text.length > 0;

  return (
    <div className="flex flex-col gap-3">
      {message.reasoning && (
        <ReasoningBlock
          text={message.reasoning}
          streaming={streaming && !hasVisibleText}
        />
      )}

      {message.parts.map((part) => {
        if (part.kind === "text") {
          return part.text ? (
            <Markdown key={part.id} content={part.text} />
          ) : null;
        }
        if (part.kind === "tool") {
          return (
            <div
              key={part.id}
              className="flex items-center gap-2 text-xs text-muted-foreground"
            >
              {part.status === "running" ? (
                <Loader2 className="size-3.5 shrink-0 animate-spin" />
              ) : (
                <CircleCheck className="size-3.5 shrink-0" />
              )}
              <span>
                {part.status === "running"
                  ? toolRunningLabel(part.tool)
                  : toolDoneLabel(part.tool)}
              </span>
            </div>
          );
        }
        return (
          <div key={part.id} className="flex flex-col gap-2">
            {part.papers.map((p) => (
              <ArticleCard key={p.arxiv_id} paper={p} onOpen={onOpenPaper} />
            ))}
          </div>
        );
      })}

      {showCursor && (
        <span
          aria-hidden
          className="-mt-1 inline-block h-4 w-2 animate-pulse rounded-sm bg-foreground/70"
        />
      )}

      {message.error && <ChatErrorAlert error={message.error} />}

      {message.interrupted && !message.error && (
        <p className="text-xs text-muted-foreground italic">Остановлено пользователем</p>
      )}
    </div>
  );
}

function ReasoningBlock({
  text,
  streaming,
}: {
  text: string;
  streaming: boolean;
}) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const open = userOpen ?? streaming;

  return (
    <details open={open} className="rounded-lg border border-border/70 bg-muted/40">
      {/* Only a click is a user choice: `toggle` also fires for programmatic
          `open` changes and would pin the block open forever. */}
      <summary
        onClick={() => setUserOpen(!open)}
        className="flex cursor-pointer select-none items-center gap-1.5 px-3 py-1.5 text-xs text-muted-foreground"
      >
        {streaming && <Loader2 className="size-3 shrink-0 animate-spin" />}
        <span>Размышления агента</span>
      </summary>
      <p className="max-h-64 overflow-y-auto px-3 pb-2.5 text-xs leading-relaxed whitespace-pre-wrap break-words text-muted-foreground/90">
        {text}
      </p>
    </details>
  );
}

function ChatErrorAlert({ error }: { error: AgentErrorEvent }) {
  if (error.code === "research_agent_not_configured") {
    return (
      <Alert className="border-amber-600/30 bg-amber-50 text-amber-900">
        <TriangleAlert />
        <AlertTitle>Исследовательский агент не настроен</AlertTitle>
        <AlertDescription className="text-amber-800">
          {error.message}
          {error.hint ? ` ${error.hint}` : ""}
        </AlertDescription>
      </Alert>
    );
  }
  return (
    <Alert variant="destructive">
      <TriangleAlert />
      <AlertTitle>Ошибка</AlertTitle>
      <AlertDescription>
        {error.message}
        {error.hint ? ` ${error.hint}` : ""}
      </AlertDescription>
    </Alert>
  );
}
