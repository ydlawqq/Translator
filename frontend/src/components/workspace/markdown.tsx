"use client";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { cn } from "@/lib/utils";

/** Markdown renderer for assistant messages, styled for the workspace theme. */
export function Markdown({
  content,
  className,
}: {
  content: string;
  className?: string;
}) {
  return (
    <div className={cn("min-w-0 text-sm leading-relaxed", className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          h1: (props) => (
            <h1 className="mt-4 mb-2 text-lg font-semibold tracking-tight first:mt-0" {...props} />
          ),
          h2: (props) => (
            <h2 className="mt-4 mb-2 text-base font-semibold tracking-tight first:mt-0" {...props} />
          ),
          h3: (props) => (
            <h3 className="mt-3 mb-1.5 text-sm font-semibold first:mt-0" {...props} />
          ),
          h4: (props) => (
            <h4 className="mt-3 mb-1.5 text-sm font-medium first:mt-0" {...props} />
          ),
          p: (props) => <p className="my-2 first:mt-0 last:mb-0" {...props} />,
          a: ({ href, children }) => (
            <a
              href={href}
              target={href?.startsWith("http") ? "_blank" : undefined}
              rel="noopener noreferrer"
              className="text-foreground underline underline-offset-2 hover:text-muted-foreground"
            >
              {children}
            </a>
          ),
          ul: (props) => (
            <ul className="my-2 ml-5 list-disc space-y-1 marker:text-muted-foreground" {...props} />
          ),
          ol: (props) => (
            <ol className="my-2 ml-5 list-decimal space-y-1 marker:text-muted-foreground" {...props} />
          ),
          li: (props) => <li className="pl-1" {...props} />,
          blockquote: (props) => (
            <blockquote
              className="my-2 border-l-2 border-border pl-3 text-muted-foreground italic"
              {...props}
            />
          ),
          code: ({ className: cls, children, ...rest }) => {
            const isBlock = /language-/.test(cls ?? "");
            if (isBlock) {
              return (
                <code
                  className="block overflow-x-auto rounded-lg bg-muted p-3 font-mono text-xs leading-relaxed"
                  {...rest}
                >
                  {children}
                </code>
              );
            }
            return (
              <code
                className="rounded bg-muted px-1.5 py-0.5 font-mono text-[0.85em]"
                {...rest}
              >
                {children}
              </code>
            );
          },
          pre: (props) => <pre className="my-2 overflow-x-auto" {...props} />,
          table: (props) => (
            <div className="my-2 overflow-x-auto">
              <table
                className="w-full border-collapse text-xs [&_td]:border [&_td]:border-border [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:border-border [&_th]:bg-muted [&_th]:px-2 [&_th]:py-1 [&_th]:font-medium"
                {...props}
              />
            </div>
          ),
          hr: () => <hr className="my-3 border-border" />,
          strong: (props) => <strong className="font-semibold" {...props} />,
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
