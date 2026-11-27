"use client";

import { useEffect, useState } from "react";
import {
  Download,
  ExternalLink,
  FileText,
  Languages,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { getErrorMessage } from "@/hooks/use-api";
import { api, paperPdfUrl, type Paper } from "@/lib/api";
import { compactAuthors, formatDate, formatRelevance } from "@/lib/format";
import { toast } from "sonner";

export interface PaperDetailsPanelProps {
  paper: Paper;
  onTranslate: () => void;
}

export function PaperDetailsPanel({ paper, onTranslate }: PaperDetailsPanelProps) {
  const [sourceState, setSourceState] = useState<{
    arxivId: string;
    value: boolean | null;
  } | null>(null);
  const hasSource =
    sourceState && sourceState.arxivId === paper.arxiv_id
      ? sourceState.value
      : undefined;

  useEffect(() => {
    let cancelled = false;
    api
      .getPaper(paper.arxiv_id)
      .then((details) => {
        if (!cancelled)
          setSourceState({ arxivId: paper.arxiv_id, value: details.has_source });
      })
      .catch((e: unknown) => {
        // The paper from search results is already complete; source
        // availability is supplementary, so only warn.
        if (!cancelled) {
          setSourceState({ arxivId: paper.arxiv_id, value: null });
          toast.warning("Не удалось загрузить детали статьи", {
            description: getErrorMessage(e),
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [paper.arxiv_id]);

  const relevance = formatRelevance(paper.relevance_score);

  return (
    <div className="flex h-full flex-col">
      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-5 py-5">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        {paper.primary_category && (
          <Badge variant="secondary" className="font-mono text-[11px]">
            {paper.primary_category}
          </Badge>
        )}
        <span className="font-mono">{paper.arxiv_id}</span>
        {paper.version != null && <span>v{paper.version}</span>}
        {relevance && <Badge variant="outline">{relevance}</Badge>}
        {hasSource === true && (
          <Badge
            variant="outline"
            className="border-emerald-600/25 bg-emerald-600/10 text-emerald-700"
          >
            Есть LaTeX-исходники
          </Badge>
        )}
        {hasSource === false && <Badge variant="outline">Только PDF</Badge>}
      </div>

      <h2 className="text-lg leading-snug font-semibold tracking-tight">
        {paper.title}
      </h2>

      <div className="text-sm text-muted-foreground">
        <p>{compactAuthors(paper.authors, 6)}</p>
        <p className="mt-1 text-xs">
          Опубликовано: {formatDate(paper.published)}
          {paper.updated && paper.updated !== paper.published
            ? ` · обновлено ${formatDate(paper.updated)}`
            : ""}
        </p>
      </div>

      <Separator />

      {paper.abstract ? (
        <div>
          <h3 className="mb-1.5 text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Аннотация
          </h3>
          <p className="text-sm leading-relaxed text-foreground/85">
            {paper.abstract}
          </p>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">Аннотация отсутствует.</p>
      )}

      {paper.comment && (
        <div>
          <h3 className="mb-1.5 text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Комментарий авторов
          </h3>
          <p className="text-sm text-foreground/75">{paper.comment}</p>
        </div>
      )}

      {paper.categories.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {paper.categories.map((c) => (
            <Badge key={c} variant="outline" className="font-mono text-[11px]">
              {c}
            </Badge>
          ))}
        </div>
      )}

      </div>

      <div className="flex shrink-0 flex-col gap-2 border-t px-5 py-4">
        <Button onClick={onTranslate} size="lg">
          <Languages data-icon="inline-start" />
          Перевести
        </Button>
        <div className="grid grid-cols-2 gap-2">
          <Button variant="outline" asChild>
            <a href={paper.abs_url} target="_blank" rel="noopener noreferrer">
              <ExternalLink data-icon="inline-start" />
              Оригинал на arXiv
            </a>
          </Button>
          <Button variant="outline" asChild>
            <a href={paperPdfUrl(paper.arxiv_id)} download>
              <Download data-icon="inline-start" />
              Скачать PDF
            </a>
          </Button>
        </div>
        <p className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          <FileText className="size-3" />
          PDF загружается через backend и кэшируется на сервере.
        </p>
      </div>
    </div>
  );
}
