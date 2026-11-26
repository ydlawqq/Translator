"use client";

import { ArrowLeft, FileText, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ArticleCard } from "@/components/workspace/article-card";
import type { Paper, SearchResponse } from "@/lib/api";

export interface SearchResultsViewProps {
  search: SearchResponse | null;
  loading: boolean;
  error: string | null;
  onBackToChat: () => void;
  onOpenPaper: (paper: Paper) => void;
  onRetry: () => void;
}

/** Center-panel view showing a stored search (from «Документы» history). */
export function SearchResultsView({
  search,
  loading,
  error,
  onBackToChat,
  onOpenPaper,
  onRetry,
}: SearchResultsViewProps) {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex flex-col gap-1 border-b px-4 py-3 sm:px-6">
        <div className="flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            onClick={onBackToChat}
            className="-ml-2"
          >
            <ArrowLeft data-icon="inline-start" />
            К чату
          </Button>
        </div>
        {loading ? (
          <Skeleton className="h-5 w-2/3" />
        ) : (
          <h2 className="truncate text-base font-semibold tracking-tight">
            {search?.query ?? "Результаты поиска"}
          </h2>
        )}
        {search && (
          <p className="text-xs text-muted-foreground">
            Найдено: {search.total}
            {search.filters.categories.length > 0 &&
              ` · категории: ${search.filters.categories.join(", ")}`}
          </p>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-3 px-4 py-5 sm:px-6">
          {loading && (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />
              Загрузка результатов…
            </div>
          )}
          {error && !loading && (
            <div className="flex flex-col gap-2 text-sm">
              <p className="text-destructive">{error}</p>
              <Button variant="outline" size="sm" className="w-fit" onClick={onRetry}>
                Повторить
              </Button>
            </div>
          )}
          {search && search.papers.length === 0 && (
            <div className="flex flex-col items-center gap-1.5 py-12 text-center">
              <FileText className="size-6 text-muted-foreground/60" />
              <p className="text-sm text-muted-foreground">
                В этом поиске нет статей
              </p>
            </div>
          )}
          {search &&
            search.papers.map((p) => (
              <ArticleCard key={p.arxiv_id} paper={p} onOpen={onOpenPaper} />
            ))}
        </div>
      </div>
    </div>
  );
}
