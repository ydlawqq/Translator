"use client";

import {
  Ellipsis,
  FileText,
  History,
  Languages,
  Plus,
  Settings,
  TriangleAlert,
} from "lucide-react";
import { toast } from "sonner";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { TranslationStatusBadge } from "@/components/workspace/translation-status-badge";
import type { ApiData } from "@/hooks/use-api";
import { getErrorMessage } from "@/hooks/use-api";
import {
  type AgentSessionListResponse,
  type HistoryItem,
  type TranslationTaskResponse,
} from "@/lib/api";
import { formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

export interface SidebarProps {
  activeSessionId: string | null;
  sessions: ApiData<AgentSessionListResponse>;
  translations: ApiData<{ translations: TranslationTaskResponse[] }>;
  history: ApiData<{ items: HistoryItem[] }>;
  onNewSearch: () => void;
  onOpenSession: (sessionId: string, title: string) => void;
  onOpenTask: (taskId: string) => void;
  onOpenSearchDocument: (itemId: string) => void;
  onDeleteHistoryItem: (itemId: string) => Promise<void>;
  onOpenSettings: () => void;
}

export function Sidebar({
  activeSessionId,
  sessions,
  translations,
  history,
  onNewSearch,
  onOpenSession,
  onOpenTask,
  onOpenSearchDocument,
  onDeleteHistoryItem,
  onOpenSettings,
}: SidebarProps) {
  const searchDocs =
    history.data?.items.filter((i) => i.type === "search") ?? [];

  return (
    <div className="flex h-full flex-col bg-sidebar">
      <div className="flex items-center gap-2.5 px-4 pt-4 pb-3">
        <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground">
          <Languages className="size-4.5" />
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-sm leading-tight font-semibold tracking-tight">
            Translator
          </p>
          <p className="text-[11px] leading-tight text-muted-foreground">
            AI Research Workspace
          </p>
        </div>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={onOpenSettings}
          aria-label="Настройки"
        >
          <Settings />
        </Button>
      </div>

      <Tabs defaultValue="searches" className="flex min-h-0 flex-1 flex-col px-3 pb-3">
        <TabsList className="w-full">
          <TabsTrigger value="searches" className="flex-1">
            Поиски
          </TabsTrigger>
          <TabsTrigger value="translations" className="flex-1">
            Переводы
          </TabsTrigger>
          <TabsTrigger value="documents" className="flex-1">
            Документы
          </TabsTrigger>
        </TabsList>

        <TabsContent value="searches" className="mt-3 min-h-0 flex-1">
          <div className="flex h-full min-h-0 flex-col gap-2">
            <Button size="sm" onClick={onNewSearch} className="w-full">
              <Plus data-icon="inline-start" />
              Новый поиск
            </Button>
            <div className="-mr-1 min-h-0 flex-1 overflow-y-auto pr-1">
              <SessionList
                data={sessions}
                activeSessionId={activeSessionId}
                onOpenSession={onOpenSession}
              />
            </div>
          </div>
        </TabsContent>

        <TabsContent value="translations" className="mt-3 min-h-0 flex-1">
          <div className="-mr-1 h-full min-h-0 overflow-y-auto pr-1">
            <TranslationList data={translations} onOpenTask={onOpenTask} />
          </div>
        </TabsContent>

        <TabsContent value="documents" className="mt-3 min-h-0 flex-1">
          <div className="-mr-1 h-full min-h-0 overflow-y-auto pr-1">
            <DocumentList
              items={searchDocs}
              history={history}
              onOpenSearchDocument={onOpenSearchDocument}
              onDelete={async (itemId) => {
                try {
                  await onDeleteHistoryItem(itemId);
                  toast.success("Удалено из истории");
                } catch (e: unknown) {
                  toast.error("Не удалось удалить", {
                    description: getErrorMessage(e),
                  });
                }
              }}
            />
          </div>
        </TabsContent>
      </Tabs>

      <div className="border-t border-sidebar-border px-3 py-2">
        <Button
          variant="ghost"
          size="sm"
          className="w-full justify-start"
          onClick={onOpenSettings}
        >
          <Settings data-icon="inline-start" />
          Настройки
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Lists
// ---------------------------------------------------------------------------

function ListMessage({
  icon,
  title,
  hint,
}: {
  icon: React.ReactNode;
  title: string;
  hint?: string;
}) {
  return (
    <div className="flex flex-col items-center gap-1.5 px-4 py-10 text-center">
      <div className="text-muted-foreground/60 [&_svg]:size-6">{icon}</div>
      <p className="text-sm font-medium text-muted-foreground">{title}</p>
      {hint && <p className="text-xs text-muted-foreground/70">{hint}</p>}
    </div>
  );
}

function ListError({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  return (
    <Alert className="mt-2">
      <TriangleAlert />
      <AlertDescription className="flex flex-col gap-2">
        <span>{message}</span>
        <Button variant="outline" size="xs" className="w-fit" onClick={onRetry}>
          Повторить
        </Button>
      </AlertDescription>
    </Alert>
  );
}

function SessionList({
  data,
  activeSessionId,
  onOpenSession,
}: {
  data: ApiData<AgentSessionListResponse>;
  activeSessionId: string | null;
  onOpenSession: (sessionId: string, title: string) => void;
}) {
  if (data.loading && !data.data) {
    return (
      <div className="flex flex-col gap-1.5 pt-1">
        {Array.from({ length: 6 }).map((_, i) => (
          <Skeleton key={i} className="h-11 w-full rounded-lg" />
        ))}
      </div>
    );
  }
  if (data.error && !data.data) {
    return <ListError message={data.error} onRetry={data.refresh} />;
  }
  const list = data.data?.sessions ?? [];
  if (list.length === 0) {
    return (
      <ListMessage
        icon={<History />}
        title="История поисков пуста"
        hint="Задайте вопрос агенту — поиск появится здесь."
      />
    );
  }
  return (
    <ul className="flex flex-col gap-0.5 pt-1">
      {list.map((s) => (
        <li key={s.session_id}>
          <button
            type="button"
            onClick={() => onOpenSession(s.session_id, s.title)}
            className={cn(
              "w-full rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-sidebar-accent focus-visible:outline-2 focus-visible:outline-ring",
              activeSessionId === s.session_id && "bg-sidebar-accent"
            )}
          >
            <p className="truncate text-sm">{s.title}</p>
            <p className="mt-0.5 text-[11px] text-muted-foreground">
              {formatRelative(s.updated_at)} · {s.message_count} сообщ.
            </p>
          </button>
        </li>
      ))}
    </ul>
  );
}

function TranslationList({
  data,
  onOpenTask,
}: {
  data: ApiData<{ translations: TranslationTaskResponse[] }>;
  onOpenTask: (taskId: string) => void;
}) {
  if (data.loading && !data.data) {
    return (
      <div className="flex flex-col gap-1.5 pt-1">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skeleton key={i} className="h-12 w-full rounded-lg" />
        ))}
      </div>
    );
  }
  if (data.error && !data.data) {
    return <ListError message={data.error} onRetry={data.refresh} />;
  }
  const list = data.data?.translations ?? [];
  if (list.length === 0) {
    return (
      <ListMessage
        icon={<Languages />}
        title="Переводов ещё не было"
        hint="Откройте статью и нажмите «Перевести»."
      />
    );
  }
  return (
    <ul className="flex flex-col gap-0.5 pt-1">
      {list.map((t) => (
        <li key={t.task_id}>
          <button
            type="button"
            onClick={() => onOpenTask(t.task_id)}
            className="w-full rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-sidebar-accent focus-visible:outline-2 focus-visible:outline-ring"
          >
            <div className="flex items-center justify-between gap-2">
              <p className="truncate text-sm">{t.paper_title || t.arxiv_id}</p>
              <TranslationStatusBadge status={t.status} />
            </div>
            <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
              {t.target_language.toUpperCase()} · {t.model_id} ·{" "}
              {formatRelative(t.updated_at)}
            </p>
          </button>
        </li>
      ))}
    </ul>
  );
}

function DocumentList({
  items,
  history,
  onOpenSearchDocument,
  onDelete,
}: {
  items: HistoryItem[];
  history: ApiData<{ items: HistoryItem[] }>;
  onOpenSearchDocument: (itemId: string) => void;
  onDelete: (itemId: string) => Promise<void>;
}) {
  if (history.loading && !history.data) {
    return (
      <div className="flex flex-col gap-1.5 pt-1">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skeleton key={i} className="h-10 w-full rounded-lg" />
        ))}
      </div>
    );
  }
  if (history.error && !history.data) {
    return <ListError message={history.error} onRetry={history.refresh} />;
  }
  if (items.length === 0) {
    return (
      <ListMessage
        icon={<FileText />}
        title="Нет сохранённых поисков"
        hint="Результаты поисков агента сохраняются в этом списке."
      />
    );
  }
  return (
    <ul className="flex flex-col gap-0.5 pt-1">
      {items.map((item) => (
        <li key={item.item_id} className="group/item relative">
          <button
            type="button"
            onClick={() => onOpenSearchDocument(item.item_id)}
            className="w-full rounded-lg py-1.5 pr-8 pl-2 text-left transition-colors hover:bg-sidebar-accent focus-visible:outline-2 focus-visible:outline-ring"
          >
            <p className="truncate text-sm">{item.title}</p>
            <p className="mt-0.5 text-[11px] text-muted-foreground">
              {formatRelative(item.created_at)}
            </p>
          </button>
          <div className="absolute top-1.5 right-1">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon-xs"
                  aria-label="Действия с записью"
                  className="opacity-0 transition-opacity group-hover/item:opacity-100 focus-visible:opacity-100"
                >
                  <Ellipsis />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem
                  variant="destructive"
                  onClick={() => void onDelete(item.item_id)}
                >
                  Удалить из истории
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </li>
      ))}
    </ul>
  );
}
