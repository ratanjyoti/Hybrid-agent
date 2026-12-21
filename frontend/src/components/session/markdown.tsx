"use client";

import { Check, Copy } from "lucide-react";
import { memo, useEffect, useState, type ComponentProps } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { cn } from "@/lib/utils";

export function CopyButton({ text, label = "Copy", className }: { text: string; label?: string; className?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          setTimeout(() => setDone(false), 1500);
        } catch {
          /* clipboard blocked: nothing to do */
        }
      }}
      className={cn(
        "inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-caption text-text-muted transition-colors hover:bg-surface-3 hover:text-text",
        className,
      )}
      aria-label={done ? "Copied" : label}
    >
      {done ? <Check className="size-3.5" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
      {done ? "Copied" : label}
    </button>
  );
}

const cache = new Map<string, string>();

/**
 * Shiki themes for code blocks. Every token colour of these reaches 4.5:1 on the code block's background
 * (surface-2: mauve2 light, mauve3 dark), comments included; github-light and github-dark did not (ask-chat-05).
 */
export const CODE_THEMES = { light: "github-light-high-contrast", dark: "github-dark-default" } as const;

/** Highlighted code with Shiki (both themes as CSS variables), loaded on first use. Plain text until it is ready. */
function Highlighted({ code, lang }: { code: string; lang: string }) {
  const key = `${lang}\0${code}`;
  // The result is kept with its key: while code streams in, an older (shorter) highlight must not be shown.
  const [done, setDone] = useState<{ key: string; html: string } | null>(null);
  const html = cache.get(key) ?? (done?.key === key ? done.html : null);
  useEffect(() => {
    if (cache.has(key)) return;
    let alive = true;
    const t = setTimeout(async () => {
      try {
        const { codeToHtml, bundledLanguages } = await import("shiki");
        const language = lang in bundledLanguages ? lang : "text";
        const out = await codeToHtml(code, {
          lang: language,
          themes: CODE_THEMES,
          defaultColor: false,
        });
        cache.set(key, out);
        if (alive) setDone({ key, html: out });
      } catch {
        /* keep plain text */
      }
    }, 120); // wait while text streams in
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [key, code, lang]);
  if (html) return <div className="shiki-wrap" dangerouslySetInnerHTML={{ __html: html }} />;
  return (
    <pre>
      <code>{code}</code>
    </pre>
  );
}

function CodeBlock({ code, lang }: { code: string; lang: string }) {
  return (
    <div className="not-prose my-3 overflow-hidden rounded-xl border bg-surface-2">
      <div className="flex h-8 items-center justify-between border-b px-3">
        <span className="font-mono text-caption text-text-muted">{lang || "text"}</span>
        <CopyButton text={code} />
      </div>
      <div className="max-h-[480px] overflow-auto p-3 font-mono text-code [&_pre]:!bg-transparent">
        <Highlighted code={code} lang={lang} />
      </div>
    </div>
  );
}

const components: ComponentProps<typeof ReactMarkdown>["components"] = {
  pre: ({ children }) => <>{children}</>,
  code: ({ className, children, ...rest }) => {
    const text = String(children ?? "");
    const lang = /language-([\w+-]+)/.exec(className ?? "")?.[1] ?? "";
    const block = Boolean(lang) || text.includes("\n");
    if (!block)
      return (
        <code className="rounded-md bg-surface-2 px-1.5 py-0.5 font-mono text-[0.9em]" {...rest}>
          {children}
        </code>
      );
    return <CodeBlock code={text.replace(/\n$/, "")} lang={lang} />;
  },
  a: ({ children, href }) => (
    <a href={href} target="_blank" rel="noreferrer noopener" className="text-brand-text underline underline-offset-2">
      {children}
    </a>
  ),
  table: ({ children }) => (
    <div className="relative my-3 overflow-x-auto rounded-xl border">
      <table className="w-full text-left text-body">{children}</table>
    </div>
  ),
  th: ({ children }) => <th className="border-b bg-surface-2 px-3 py-2 font-medium">{children}</th>,
  td: ({ children }) => <td className="border-b px-3 py-2">{children}</td>,
};

/** Assistant markdown (GFM). */
export const Markdown = memo(function Markdown({ text, className }: { text: string; className?: string }) {
  return (
    <div
      className={cn(
        "text-reading break-words [&_h1]:mt-4 [&_h1]:mb-2 [&_h1]:text-section [&_h1]:font-semibold [&_h2]:mt-4 [&_h2]:mb-2 [&_h2]:text-section [&_h2]:font-semibold [&_h3]:mt-3 [&_h3]:mb-1 [&_h3]:font-semibold [&_li]:my-0.5 [&_ol]:my-2 [&_ol]:list-decimal [&_ol]:pl-6 [&_p]:my-2 [&_p:first-child]:mt-0 [&_p:last-child]:mb-0 [&_ul]:my-2 [&_ul]:list-disc [&_ul]:pl-6 [&_blockquote]:border-l-2 [&_blockquote]:pl-3 [&_blockquote]:text-text-muted",
        className,
      )}
    >
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {text}
      </ReactMarkdown>
    </div>
  );
});
