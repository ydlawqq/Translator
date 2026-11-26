"use client";

import { useEffect, useRef, useState } from "react";
import {
  Ban,
  Circle,
  CircleCheck,
  CircleX,
  Download,
  Loader2,
  RefreshCw,
} from "lucide-react";
import { toast } from "sonner";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { TranslationStatusBadge } from "@/components/workspace/translation-status-badge";
import { getErrorMessage, useTranslationTask } from "@/hooks/use-api";
import {
  api,
  isTaskActive,
  STAGE_ORDER,
} from "@/lib/api";
import {
  formatDateTime,
  formatFileSize,
  formatMoney,
  formatNumber,
} from "@/lib/format";

const STAGE_LABELS: Record<string, string> = {
  downloading: "Скачивание документа",
  extracting: "Извлечение содержимого",
  processing: "Обработка",
  translating: "Перевод",
  generating_pdf: "Генерация PDF",
  completed: "Готово",
};

const STAGES = STAGE_ORDER.filter((s) => s !== "queued");

export interface TranslationProgressPanelProps {
  taskId: string;
  /** Refresh sidebar lists once the task reaches a terminal state. */
  onTerminal: () => void;
  /** Switch the panel to a newly created retry task. */
  onRetryCreated: (newTaskId: string) => void;
}

export function TranslationProgressPanel({
  taskId,
  onTerminal,
  onRetryCreated,
}: TranslationProgressPanelProps) {
  const { task, loading, error, liveConnected, lastActiveStatus, refetch } =
    useTranslationTask(taskId);
  const [cancelling, setCancelling] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const terminalFiredRef = useRef<string | null>(null);
  const onTerminalRef = useRef(onTerminal);
  useEffect(() => {
    onTerminalRef.current = onTerminal;
  });

  const status = task?.status;

  // Notify parent lists exactly once per terminal status per task.
  useEffect(() => {
    if (!status || !["completed", "failed", "cancelled"].includes(status)) return;
    const key = `${taskId}:${status}`;
    if (terminalFiredRef.current !== key) {
      terminalFiredRef.current = key;
      onTerminalRef.current();
    }
  }, [taskId, status]);

  if (loading && !task) {
    return (
      <div className="flex flex-col gap-4 px-5 py-5">
        <Skeleton className="h-5 w-3/4" />
        <Skeleton className="h-2 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error && !task) {
    return (
      <div className="px-5 py-5">
        <Alert variant="destructive">
          <CircleX />
          <AlertTitle>Не удалось загрузить задачу</AlertTitle>
          <AlertDescription>{error}</AlertDescription>
        </Alert>
        <Button
          variant="outline"
          className="mt-3"
          onClick={() => void refetch()}
        >
          <RefreshCw data-icon="inline-start" />
          Повторить
        </Button>
      </div>
    );
  }

  if (!task) return null;

  const active = isTaskActive(task.status);
  const statusIndex = STAGE_ORDER.indexOf(task.status);
  const failedBase =
    task.status === "failed" || task.status === "cancelled"
      ? STAGE_ORDER.indexOf(lastActiveStatus ?? "downloading")
      : -1;

  const handleCancel = async () => {
    setCancelling(true);
    try {
      const res = await api.cancelTranslation(task.task_id);
      toast.info(
        res.status === "cancelled"
          ? "Задача отменена"
          : "Отмена запрошена — задача остановится между блоками"
      );
      await refetch();
    } catch (e: unknown) {
      toast.error("Не удалось отменить задачу", {
        description: getErrorMessage(e),
      });
    } finally {
      setCancelling(false);
    }
  };

  const handleRetry = async () => {
    setRetrying(true);
    try {
      const res = await api.retryTranslation(task.task_id);
      toast.success("Создана новая задача перевода");
      onRetryCreated(res.task_id);
    } catch (e: unknown) {
      toast.error("Не удалось повторить перевод", {
        description: getErrorMessage(e),
      });
    } finally {
      setRetrying(false);
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="flex flex-col gap-5 px-5 py-5">
        <div>
          <h2 className="text-sm leading-snug font-medium">
            {task.paper_title || "Перевод статьи"}
          </h2>
          <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
            <span className="font-mono">{task.arxiv_id}</span>
            <span aria-hidden>·</span>
            <span className="font-mono">{task.model_id}</span>
            <span aria-hidden>·</span>
            <span>→ {task.target_language.toUpperCase()}</span>
          </p>
        </div>

        <div className="flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <TranslationStatusBadge status={task.status} />
            {active && liveConnected && (
              <span className="text-[11px] text-muted-foreground">
                обновляется в реальном времени
              </span>
            )}
            {active && !liveConnected && (
              <span className="text-[11px] text-muted-foreground">
                опрос каждые 3 с
              </span>
            )}
            {task.finished_at && (
              <span className="text-[11px] text-muted-foreground">
                {formatDateTime(task.finished_at)}
              </span>
            )}
          </div>

          {active && (
            <div className="flex flex-col gap-1.5">
              <Progress value={Math.max(2, task.progress_percent)} />
              <div className="flex items-center justify-between text-xs text-muted-foreground">
                <span className="truncate">
                  {task.status_message || STAGE_LABELS[task.status]}
                </span>
                <span className="tabular-nums">{task.progress_percent}%</span>
              </div>
            </div>
          )}
        </div>

        <ol className="flex flex-col gap-0.5">
          {STAGES.map((stage) => {
            const idx = STAGE_ORDER.indexOf(stage);
            let state: "done" | "active" | "pending" | "error" | "cancelled" =
              "pending";
            if (task.status === "completed" || statusIndex > idx) {
              state = "done";
            } else if (statusIndex === idx) {
              state = "active";
            }
            if (failedBase >= 0) {
              if (idx < failedBase) state = "done";
              else if (idx === failedBase)
                state =
                  task.status === "failed" ? "error" : "cancelled";
              else state = "pending";
            }
            return (
              <li
                key={stage}
                className="flex items-center gap-2.5 py-1.5 text-sm"
              >
                <span className="flex size-5 shrink-0 items-center justify-center">
                  {state === "done" && (
                    <CircleCheck className="size-4.5 text-emerald-600" />
                  )}
                  {state === "active" && (
                    <Loader2 className="size-4.5 animate-spin text-foreground" />
                  )}
                  {state === "pending" && (
                    <Circle className="size-4.5 text-border" />
                  )}
                  {state === "error" && (
                    <CircleX className="size-4.5 text-destructive" />
                  )}
                  {state === "cancelled" && (
                    <CircleX className="size-4.5 text-muted-foreground" />
                  )}
                </span>
                <span
                  className={
                    state === "done"
                      ? "text-muted-foreground"
                      : state === "pending"
                        ? "text-muted-foreground/60"
                        : "font-medium"
                  }
                >
                  {STAGE_LABELS[stage]}
                </span>
              </li>
            );
          })}
        </ol>

        {task.status === "failed" && (
          <Alert variant="destructive">
            <CircleX />
            <AlertTitle>Перевод завершился ошибкой</AlertTitle>
            <AlertDescription>
              {task.error || task.status_message || "Неизвестная ошибка"}
            </AlertDescription>
          </Alert>
        )}

        {task.status === "cancelled" && (
          <p className="text-sm text-muted-foreground">
            Задача была отменена. Можно запустить перевод повторно — будет
            создана новая задача с теми же параметрами.
          </p>
        )}

        {(task.estimated_cost != null || task.actual_cost != null) && (
          <>
            <Separator />
            <div className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs">
              {task.estimated_cost != null && (
                <>
                  <span className="text-muted-foreground">Оценка стоимости</span>
                  <span className="text-right tabular-nums">
                    ≈ {formatMoney(task.estimated_cost)}
                  </span>
                </>
              )}
              {task.actual_cost != null && (
                <>
                  <span className="text-muted-foreground">Фактическая стоимость</span>
                  <span className="text-right font-medium tabular-nums">
                    {formatMoney(task.actual_cost)}
                  </span>
                </>
              )}
              {task.tokens_used.prompt_tokens != null && (
                <>
                  <span className="text-muted-foreground">Входные токены</span>
                  <span className="text-right tabular-nums">
                    {formatNumber(task.tokens_used.prompt_tokens)}
                  </span>
                </>
              )}
              {task.tokens_used.completion_tokens != null && (
                <>
                  <span className="text-muted-foreground">Выходные токены</span>
                  <span className="text-right tabular-nums">
                    {formatNumber(task.tokens_used.completion_tokens)}
                  </span>
                </>
              )}
            </div>
          </>
        )}

        {task.status === "completed" && task.result && (
          <div className="rounded-lg border p-3">
            <p className="text-sm font-medium">Перевод готов</p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {task.result.pages != null && `${task.result.pages} стр. · `}
              {task.result.file_size != null && formatFileSize(task.result.file_size)}
              {task.result.mode === "latex" && " · из LaTeX-исходников"}
              {task.result.mode === "pdf" && " · из PDF"}
            </p>
            <Button className="mt-3 w-full" asChild>
              <a href={task.result.download_url} download>
                <Download data-icon="inline-start" />
                Скачать переведённый PDF
              </a>
            </Button>
          </div>
        )}

        <div className="mt-auto flex flex-col gap-2 pt-2">
          {active && (
            <Button
              variant="destructive"
              onClick={() => void handleCancel()}
              disabled={cancelling}
            >
              {cancelling ? (
                <>
                  <Loader2 data-icon="inline-start" className="animate-spin" />
                  Отмена…
                </>
              ) : (
                <>
                  <Ban data-icon="inline-start" />
                  Отменить перевод
                </>
              )}
            </Button>
          )}
          {(task.status === "failed" || task.status === "cancelled") && (
            <Button onClick={() => void handleRetry()} disabled={retrying}>
              {retrying ? (
                <>
                  <Loader2 data-icon="inline-start" className="animate-spin" />
                  Создание задачи…
                </>
              ) : (
                <>
                  <RefreshCw data-icon="inline-start" />
                  Повторить перевод
                </>
              )}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
