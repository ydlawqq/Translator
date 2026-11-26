"use client";

import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PaperDetailsPanel } from "@/components/workspace/paper-details";
import { TranslationFormPanel } from "@/components/workspace/translation-form";
import { TranslationProgressPanel } from "@/components/workspace/translation-progress";
import type { Paper } from "@/lib/api";

export type RightPanelState =
  | { view: "details"; paper: Paper }
  | { view: "translate"; paper: Paper }
  | { view: "task"; taskId: string; paper: Paper | null };

export interface RightPanelProps {
  state: RightPanelState;
  onClose: () => void;
  onTranslate: (paper: Paper) => void;
  onBackToDetails: (paper: Paper) => void;
  onTaskStarted: (taskId: string, paper: Paper) => void;
  onTaskSwitch: (taskId: string) => void;
  onListsRefresh: () => void;
}

const TITLES: Record<RightPanelState["view"], string> = {
  details: "Статья",
  translate: "Настройки перевода",
  task: "Перевод",
};

export function RightPanel({
  state,
  onClose,
  onTranslate,
  onBackToDetails,
  onTaskStarted,
  onTaskSwitch,
  onListsRefresh,
}: RightPanelProps) {
  return (
    <div className="flex h-full flex-col bg-background">
      <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b pr-2 pl-5">
        <h2 className="text-sm font-medium text-muted-foreground">
          {TITLES[state.view]}
        </h2>
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={onClose}
          aria-label="Закрыть панель"
        >
          <X />
        </Button>
      </header>
      <div className="min-h-0 flex-1">
        {state.view === "details" && (
          <PaperDetailsPanel
            paper={state.paper}
            onTranslate={() => onTranslate(state.paper)}
          />
        )}
        {state.view === "translate" && (
          <TranslationFormPanel
            paper={state.paper}
            onBack={() => onBackToDetails(state.paper)}
            onStarted={(taskId) => onTaskStarted(taskId, state.paper)}
          />
        )}
        {state.view === "task" && (
          <TranslationProgressPanel
            taskId={state.taskId}
            onTerminal={onListsRefresh}
            onRetryCreated={onTaskSwitch}
          />
        )}
      </div>
    </div>
  );
}
