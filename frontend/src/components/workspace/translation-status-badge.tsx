"use client";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { TaskStatus } from "@/lib/api";

export const TASK_STATUS_LABELS: Record<TaskStatus, string> = {
  queued: "В очереди",
  downloading: "Скачивание",
  extracting: "Извлечение",
  processing: "Обработка",
  translating: "Перевод",
  generating_pdf: "Генерация PDF",
  completed: "Завершён",
  failed: "Ошибка",
  cancelled: "Отменён",
};

const ACTIVE_STATUSES: TaskStatus[] = [
  "queued",
  "downloading",
  "extracting",
  "processing",
  "translating",
  "generating_pdf",
];

export function TranslationStatusBadge({
  status,
  className,
}: {
  status: TaskStatus;
  className?: string;
}) {
  const active = ACTIVE_STATUSES.includes(status);
  return (
    <Badge
      className={cn(
        "gap-1",
        status === "completed" &&
          "border-emerald-600/20 bg-emerald-600/10 text-emerald-700",
        status === "failed" &&
          "border-destructive/25 bg-destructive/10 text-destructive",
        (status === "cancelled" || status === "queued") &&
          "border-border bg-muted text-muted-foreground",
        className
      )}
    >
      {active && (
        <span
          aria-hidden
          className="size-1.5 animate-pulse rounded-full bg-current"
        />
      )}
      {TASK_STATUS_LABELS[status]}
    </Badge>
  );
}
