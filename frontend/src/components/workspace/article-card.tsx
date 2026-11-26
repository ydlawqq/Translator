"use client";

import { useState } from "react";
import { ArrowUpRight } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { compactAuthors, formatDate, formatRelevance } from "@/lib/format";
import type { Paper } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface ArticleCardProps {
  paper: Paper;
  onOpen?: (paper: Paper) => void;
  className?: string;
}

/** Article card used inside chat `results` events and search result lists. */
export function ArticleCard({ paper, onOpen, className }: ArticleCardProps) {
  const [expanded, setExpanded] = useState(false);
  const relevance = formatRelevance(paper.relevance_score);
  const abstract = paper.abstract?.trim();

  return (
    <article
      className={cn(
        "group/card rounded-xl border bg-card p-4 transition-colors hover:border-foreground/20",
        className
      )}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
        {paper.primary_category && (
          <Badge variant="secondary" className="font-mono text-[11px]">
            {paper.primary_category}
          </Badge>
        )}
        <span className="font-mono text-[11px]">{paper.arxiv_id}</span>
        <span aria-hidden>·</span>
        <time dateTime={paper.published ?? undefined}>
          {formatDate(paper.published)}
        </time>
        {relevance && (
          <Badge variant="outline" className="ml-auto tabular-nums">
            {relevance}
          </Badge>
        )}
      </div>

      <h3 className="mt-2 leading-snug font-medium">
        <button
          type="button"
          onClick={() => onOpen?.(paper)}
          className="text-left hover:underline focus-visible:outline-2 focus-visible:outline-ring"
        >
          {paper.title}
        </button>
      </h3>

      <p className="mt-1 text-xs text-muted-foreground">
        {compactAuthors(paper.authors)}
      </p>

      {abstract && (
        <div className="mt-2">
          <p
            className={cn(
              "text-sm leading-relaxed text-foreground/80",
              !expanded && "line-clamp-3"
            )}
          >
            {abstract}
          </p>
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="mt-1 text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline focus-visible:outline-2 focus-visible:outline-ring"
          >
            {expanded ? "свернуть" : "показать полностью"}
          </button>
        </div>
      )}

      <div className="mt-3 flex items-center gap-2">
        {onOpen && (
          <Button variant="outline" size="sm" onClick={() => onOpen(paper)}>
            Открыть
            <ArrowUpRight data-icon="inline-end" />
          </Button>
        )}
        {paper.abs_url && (
          <a
            href={paper.abs_url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-xs text-muted-foreground underline-offset-2 hover:text-foreground hover:underline focus-visible:outline-2 focus-visible:outline-ring"
          >
            arxiv.org
          </a>
        )}
      </div>
    </article>
  );
}
