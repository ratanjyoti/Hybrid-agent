"use client";

import { FileDiff, GitMerge, GitPullRequest, RotateCcw, Undo2 } from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useState } from "react";

import { EmptyState, ErrorState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { Button } from "@/components/ui/button";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { errorMessage } from "@/lib/api/client";
import { useChangeFile, useChanges } from "@/lib/api/hooks";
import { unifiedDiff } from "@/lib/diff";
import { useUi } from "@/lib/store/ui";
import { useMedia } from "@/lib/use-dark";
import { cn } from "@/lib/utils";

import { useWorkspaceActions } from "./actions";

const DiffView = dynamic(() => import("./monaco").then((m) => m.DiffView), {
  ssr: false,
  loading: () => <div className="p-4 text-small text-text-muted">Loading the diff...</div>,
});

const BADGE: Record<string, { letter: string; cls: string; label: string }> = {
  added: { letter: "A", cls: "bg-success-soft text-success-text", label: "Added" },
  modified: { letter: "M", cls: "bg-info-soft text-info-text", label: "Modified" },
  deleted: { letter: "D", cls: "bg-danger-soft text-danger-text", label: "Deleted" },
  renamed: { letter: "R", cls: "bg-warning-soft text-warning-text", label: "Renamed" },
};

type View = "inline" | "split" | "text";

function Diff({ sessionId, path }: { sessionId: string; path: string }) {
  const file = useChangeFile(sessionId, path);
  const wide = useMedia("(min-width: 1600px)");
  const [view, setView] = useState<View | null>(null);
  const v: View = view ?? (wide ? "split" : "inline");
  if (file.isPending) return <ListSkeleton rows={8} />;
  if (file.isError) return <ErrorState message={errorMessage(file.error)} onRetry={() => file.refetch()} />;
  const d = file.data;
  if (d.too_large) return <p className="p-4 text-small text-text-muted">This file is too large to show.</p>;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center justify-between gap-2 border-b px-3 py-1.5">
        <span className="truncate font-mono text-code" title={path}>
          {path}
        </span>
        <ToggleGroup type="single" size="sm" value={v} onValueChange={(x) => x && setView(x as View)} aria-label="Diff view">
          <ToggleGroupItem value="inline">Inline</ToggleGroupItem>
          <ToggleGroupItem value="split">Side by side</ToggleGroupItem>
          <ToggleGroupItem value="text">Text</ToggleGroupItem>
        </ToggleGroup>
      </div>
      <div className="min-h-0 flex-1" data-testid="diff-view">
        {v === "text" ? (
          <pre className="h-full overflow-auto p-3 font-mono text-code" aria-label={`Unified diff of ${path}`}>
            {unifiedDiff(d.original ?? "", d.modified ?? "")}
          </pre>
        ) : (
          <DiffView original={d.original ?? ""} modified={d.modified ?? ""} language={d.language} sideBySide={v === "split"} path={path} />
        )}
      </div>
    </div>
  );
}

/** Changes tab (plan 7.4). */
export function ChangesTab({ sessionId }: { sessionId: string }) {
  const changes = useChanges(sessionId);
  const focusPath = useUi((s) => s.focusPath);
  const clearFocus = useUi((s) => s.clearFocusPath);
  const actions = useWorkspaceActions();
  const [selected, setSelected] = useState<string | null>(null);
  const files = changes.data?.files ?? [];

  useEffect(() => {
    if (focusPath) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- "Open in Changes" selects the file once
      setSelected(focusPath);
      clearFocus();
    }
  }, [focusPath, clearFocus]);

  const current = selected && files.some((f) => f.path === selected) ? selected : (files[0]?.path ?? null);

  if (changes.isPending) return <div className="p-3"><ListSkeleton rows={4} /></div>;
  if (changes.isError)
    return (
      <div className="p-3">
        <ErrorState message={errorMessage(changes.error)} onRetry={() => changes.refetch()} />
      </div>
    );

  return (
    <div className="flex h-full min-h-0 flex-col">
      {files.length === 0 ? (
        <EmptyState icon={FileDiff} title="No changes yet" description="Files the agent changes in this session appear here." className="flex-1" />
      ) : (
        <>
          <ul className="max-h-[40%] shrink-0 overflow-y-auto border-b p-1.5" aria-label="Changed files">
            {files.map((f) => {
              const b = BADGE[f.status] ?? BADGE.modified;
              return (
                <li key={f.path} className="group flex items-center">
                  <button
                    type="button"
                    onClick={() => setSelected(f.path)}
                    aria-current={f.path === current ? "true" : undefined}
                    className={cn(
                      "flex h-8 min-w-0 flex-1 items-center gap-2 rounded-md px-2 text-left text-small hover:bg-surface-2",
                      f.path === current && "bg-surface-3 hover:bg-surface-3",
                    )}
                  >
                    <span className={cn("flex size-5 shrink-0 items-center justify-center rounded text-caption font-semibold", b.cls)} title={b.label}>
                      {b.letter}
                      <span className="sr-only">{b.label}</span>
                    </span>
                    <span className="min-w-0 truncate font-mono text-code" title={f.path}>
                      {f.path}
                    </span>
                    <span className="ml-auto shrink-0 font-mono text-caption tabular-nums">
                      <span className="text-success-text">+{f.additions}</span> <span className="text-danger-text">-{f.deletions}</span>
                    </span>
                  </button>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="ml-1 shrink-0 opacity-100 min-[900px]:opacity-0 min-[900px]:group-focus-within:opacity-100 min-[900px]:group-hover:opacity-100"
                    onClick={() => actions.revert(f.path)}
                    aria-label={`Revert ${f.path}`}
                  >
                    <RotateCcw aria-hidden /> Revert
                  </Button>
                </li>
              );
            })}
          </ul>
          <div className="min-h-0 flex-1">{current && <Diff key={current} sessionId={sessionId} path={current} />}</div>
        </>
      )}
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-t px-3 py-2">
        <Button variant="outline" size="sm" onClick={actions.undo} disabled={actions.running}>
          <Undo2 aria-hidden /> Undo last task
        </Button>
        <Button variant="outline" size="sm" className="ml-auto" onClick={actions.merge} disabled={actions.running || files.length === 0}>
          <GitMerge aria-hidden /> Merge into main
        </Button>
        <Button size="sm" onClick={actions.push} disabled={actions.running || files.length === 0}>
          <GitPullRequest aria-hidden /> Push to GitHub
        </Button>
      </div>
    </div>
  );
}
