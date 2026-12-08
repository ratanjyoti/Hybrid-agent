"use client";

import { ChevronRight, FolderGit2 } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";

import { StatusDot } from "@/components/common/status";
import { ListSkeleton } from "@/components/common/skeletons";
import { useProjectSessions, useProjects, useSearchSessions, type Project, type Session } from "@/lib/api/hooks";
import { relativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

function SessionRow({ s, active, onNavigate }: { s: Session; active: boolean; onNavigate?: () => void }) {
  return (
    <li>
      <Link
        href={`/s/${s.id}`}
        onClick={onNavigate}
        aria-current={active ? "page" : undefined}
        className={cn(
          "group flex h-8 items-center gap-2 rounded-md px-2 text-small transition-colors hover:bg-surface-3",
          active && "bg-brand-soft font-medium text-text hover:bg-brand-soft",
        )}
        title={s.title}
      >
        <StatusDot status={s.status} hasRun={s.last_seq > 0} />
        <span className="min-w-0 flex-1 truncate">{s.title || "New session"}</span>
        <span className="shrink-0 text-caption text-text-muted tabular-nums">{relativeTime(s.updated_at)}</span>
      </Link>
    </li>
  );
}

function ProjectGroup({ project, activeId, onNavigate }: { project: Project; activeId?: string; onNavigate?: () => void }) {
  const q = useProjectSessions(project.id);
  const [open, setOpen] = useState(true);
  const sessions = q.data?.pages.flatMap((p) => p.items) ?? [];
  if (q.isSuccess && sessions.length === 0) return null;
  return (
    <li>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex h-7 w-full items-center gap-1.5 rounded-md px-2 text-caption font-medium text-text-muted hover:text-text"
      >
        <ChevronRight className={cn("size-3.5 transition-transform", open && "rotate-90")} aria-hidden />
        <span className="truncate" title={project.name}>
          {project.name}
        </span>
      </button>
      {open && (
        <ul className="mt-0.5 space-y-0.5">
          {q.isPending && <ListSkeleton rows={2} />}
          {sessions.map((s) => (
            <SessionRow key={s.id} s={s} active={s.id === activeId} onNavigate={onNavigate} />
          ))}
          {q.hasNextPage && (
            <li>
              <button
                type="button"
                onClick={() => q.fetchNextPage()}
                disabled={q.isFetchingNextPage}
                className="h-7 px-2 text-caption text-brand-text hover:underline"
              >
                {q.isFetchingNextPage ? "Loading..." : "Show more"}
              </button>
            </li>
          )}
        </ul>
      )}
    </li>
  );
}

/** Sessions grouped by project, newest first (plan 7.4); a flat result list while searching. */
export function SessionList({ query, onNavigate }: { query: string; onNavigate?: () => void }) {
  const params = useParams<{ sessionId?: string }>();
  const projects = useProjects();
  const search = useSearchSessions(query);
  const activeId = params?.sessionId;

  if (query.trim()) {
    const items = search.data?.items ?? [];
    return (
      <div aria-live="polite">
        {search.isPending ? (
          <ListSkeleton rows={3} />
        ) : items.length ? (
          <ul className="space-y-0.5">
            {items.map((s) => (
              <SessionRow key={s.id} s={s} active={s.id === activeId} onNavigate={onNavigate} />
            ))}
          </ul>
        ) : (
          <p className="px-2 py-3 text-small text-text-muted">No sessions match “{query}”.</p>
        )}
      </div>
    );
  }
  if (projects.isPending) return <ListSkeleton rows={6} />;
  const list = projects.data?.items ?? [];
  if (!list.length) {
    return (
      <div className="flex flex-col items-start gap-1 px-2 py-3 text-small text-text-muted">
        <FolderGit2 className="size-4" aria-hidden />
        <p>No sessions yet. Create a project, then describe what to build.</p>
      </div>
    );
  }
  return (
    <ul className="space-y-2">
      {list.map((p) => (
        <ProjectGroup key={p.id} project={p} activeId={activeId} onNavigate={onNavigate} />
      ))}
    </ul>
  );
}
