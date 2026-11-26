"use client";

import { useCallback, useEffect, useState } from "react";
import { PanelLeft, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ChatPanel } from "@/components/workspace/chat-panel";
import { RightPanel, type RightPanelState } from "@/components/workspace/right-panel";
import { SearchResultsView } from "@/components/workspace/search-results";
import { SettingsDialog } from "@/components/workspace/settings-dialog";
import { Sidebar } from "@/components/workspace/sidebar";
import { getErrorMessage, useApiData } from "@/hooks/use-api";
import {
  api,
  type Paper,
  type SearchResponse,
  type TranslationTaskResponse,
} from "@/lib/api";
import { cn } from "@/lib/utils";

// ---------------------------------------------------------------------------
// Workspace — owns shared state and list data; children are presentational.
// ---------------------------------------------------------------------------

export function Workspace() {
  const [session, setSession] = useState<{ id: string | null; title: string | null }>({
    id: null,
    title: null,
  });
  const [sessionToken, setSessionToken] = useState(0);
  const [resetToken, setResetToken] = useState(0);
  const [panel, setPanel] = useState<RightPanelState | null>(null);
  const [centerView, setCenterView] = useState<"chat" | "search">("chat");
  const [searchContext, setSearchContext] = useState<SearchResponse | null>(null);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);

  const sessions = useApiData(() => api.getAgentSessions(), []);
  const translations = useApiData(() => api.getTranslations(), []);
  const history = useApiData(() => api.getHistory(50), []);

  const refreshLists = useCallback(() => {
    translations.refresh();
    history.refresh();
  }, [translations, history]);

  // Escape closes the mobile overlays (topmost first).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (settingsOpen) return; // Radix dialog closes itself
      if (panel) setPanel(null);
      else if (sidebarOpen) setSidebarOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [panel, sidebarOpen, settingsOpen]);

  // Chat ---------------------------------------------------------------

  const handleOpenSession = useCallback((sessionId: string, title: string) => {
    setSession({ id: sessionId, title });
    setSessionToken((t) => t + 1);
    setCenterView("chat");
    setSearchContext(null);
    setSidebarOpen(false);
  }, []);

  const handleNewSearch = useCallback(() => {
    setSession({ id: null, title: null });
    setResetToken((t) => t + 1);
    setCenterView("chat");
    setSearchContext(null);
    setSidebarOpen(false);
  }, []);

  const handleSessionChanged = useCallback(
    (sessionId: string, title: string | null) => {
      setSession((prev) => ({ id: sessionId, title: title ?? prev.title }));
      sessions.refresh();
    },
    [sessions]
  );

  // Papers / translation panel ------------------------------------------

  const handleOpenPaper = useCallback((paper: Paper) => {
    setPanel({ view: "details", paper });
  }, []);

  const handleOpenTask = useCallback(
    (taskId: string) => {
      const task = translations.data?.translations.find(
        (t) => t.task_id === taskId
      );
      const paper: Paper | null = task
        ? paperFromTask(task)
        : null;
      setPanel({ view: "task", taskId, paper });
      setSidebarOpen(false);
    },
    [translations.data]
  );

  const handleDeleteHistoryItem = useCallback(
    async (itemId: string) => {
      await api.deleteHistoryItem(itemId);
      history.refresh();
    },
    [history]
  );

  // Documents → stored search -------------------------------------------

  const loadSearchDocument = useCallback(async (itemId: string) => {
    const searchId = itemId.startsWith("search:")
      ? itemId.slice("search:".length)
      : itemId;
    setCenterView("search");
    setSearchLoading(true);
    setSearchError(null);
    setSidebarOpen(false);
    try {
      const response = await api.getSearch(searchId);
      setSearchContext(response);
    } catch (e: unknown) {
      setSearchContext(null);
      setSearchError(getErrorMessage(e));
      toast.error("Не удалось открыть сохранённый поиск", {
        description: getErrorMessage(e),
      });
    } finally {
      setSearchLoading(false);
    }
  }, []);

  const sidebar = (
    <Sidebar
      activeSessionId={session.id}
      sessions={sessions}
      translations={translations}
      history={history}
      onNewSearch={handleNewSearch}
      onOpenSession={handleOpenSession}
      onOpenTask={handleOpenTask}
      onOpenSearchDocument={(itemId) => void loadSearchDocument(itemId)}
      onDeleteHistoryItem={handleDeleteHistoryItem}
      onOpenSettings={() => setSettingsOpen(true)}
    />
  );

  const rightPanel = panel ? (
    <RightPanel
      state={panel}
      onClose={() => setPanel(null)}
      onTranslate={(paper) => setPanel({ view: "translate", paper })}
      onBackToDetails={(paper) => setPanel({ view: "details", paper })}
      onTaskStarted={(taskId, paper) => {
        setPanel({ view: "task", taskId, paper });
        refreshLists();
      }}
      onTaskSwitch={(taskId) => {
        setPanel((prev) =>
          prev && prev.view === "task"
            ? { view: "task", taskId, paper: prev.paper }
            : prev
        );
        refreshLists();
      }}
      onListsRefresh={refreshLists}
    />
  ) : null;

  return (
    <div className="flex h-dvh overflow-hidden">
      {/* Sidebar — static on desktop, drawer on mobile */}
      <aside className="hidden w-70 shrink-0 border-r md:block">
        {sidebar}
      </aside>

      <div
        className={cn(
          "fixed inset-0 z-40 md:hidden",
          sidebarOpen ? "" : "pointer-events-none"
        )}
        aria-hidden={!sidebarOpen}
      >
        <div
          className={cn(
            "absolute inset-0 bg-black/40 transition-opacity",
            sidebarOpen ? "opacity-100" : "opacity-0"
          )}
          onClick={() => setSidebarOpen(false)}
        />
        <aside
          className={cn(
            "absolute inset-y-0 left-0 flex w-70 border-r bg-sidebar shadow-xl transition-transform duration-200",
            sidebarOpen ? "translate-x-0" : "-translate-x-full"
          )}
        >
          {sidebar}
        </aside>
      </div>

      {/* Center column */}
      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-2 border-b pr-2 pl-2 sm:pl-4">
          <Button
            variant="ghost"
            size="icon-sm"
            className="md:hidden"
            onClick={() => setSidebarOpen(true)}
            aria-label="Открыть меню"
          >
            <PanelLeft />
          </Button>
          <h1 className="min-w-0 flex-1 truncate text-sm font-medium">
            {centerView === "search"
              ? (searchContext?.query ?? "Сохранённый поиск")
              : (session.title ?? "Новый поиск")}
          </h1>
          {panel && (
            <Button
              variant="ghost"
              size="icon-sm"
              className="lg:hidden"
              onClick={() => setPanel(null)}
              aria-label="Закрыть панель"
            >
              <X />
            </Button>
          )}
        </header>

        {centerView === "search" ? (
          <SearchResultsView
            search={searchContext}
            loading={searchLoading}
            error={searchError}
            onBackToChat={() => setCenterView("chat")}
            onOpenPaper={handleOpenPaper}
            onRetry={() => {
              if (searchContext) void loadSearchDocument(`search:${searchContext.search_id}`);
            }}
          />
        ) : (
          <ChatPanel
            session={session}
            sessionToken={sessionToken}
            resetToken={resetToken}
            onSessionChanged={handleSessionChanged}
            onSessionsRefresh={sessions.refresh}
            onOpenPaper={handleOpenPaper}
          />
        )}
      </main>

      {/* Right panel — static column on desktop, overlay on mobile */}
      {panel && (
        <aside className="hidden w-105 shrink-0 border-l lg:block">
          {rightPanel}
        </aside>
      )}
      {panel && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div
            className="absolute inset-0 bg-black/40"
            onClick={() => setPanel(null)}
          />
          <aside className="absolute inset-y-0 right-0 flex w-105 max-w-[calc(100vw-2rem)] flex-col border-l bg-background shadow-xl">
            {rightPanel}
          </aside>
        </div>
      )}

      <SettingsDialog
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        onSaved={() => {
          translations.refresh();
        }}
      />
    </div>
  );
}

function paperFromTask(task: TranslationTaskResponse): Paper {
  return {
    arxiv_id: task.arxiv_id,
    title: task.paper_title ?? task.arxiv_id,
    authors: [],
    abstract: null,
    published: null,
    updated: null,
    categories: [],
    primary_category: null,
    pdf_url: "",
    abs_url: "",
    comment: null,
    version: 1,
    relevance_score: null,
  };
}
