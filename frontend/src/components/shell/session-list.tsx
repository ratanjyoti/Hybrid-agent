"use client";

import { ChevronRight, FolderGit2, Trash2 } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { StatusDot } from "@/components/common/status";
import { ListSkeleton } from "@/components/common/skeletons";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { errorMessage } from "@/lib/api/client";
import {
  useDeleteSession,
  useNoProject,
  useProjectSessions,
  useProjects,
  useSearchSessions,
  type Project,
  type Session,
} from "@/lib/api/hooks";
import { relativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

type OnDelete = (s: Session) => void;

function SessionRow({
  s,
  active,
  onNavigate,
  onDelete,
}: {
  s: Session;
  active: boolean;
  onNavigate?: () => void;
  onDelete: OnDelete;
}) {
  const title = s.title || "New session";
  return (
    <li className="group/row relative">
      <Link
        href={`/s/${s.id}`}
        onClick={onNavigate}
        aria-current={active ? "page" : undefined}
        className={cn(
          "flex h-8 items-center gap-2 rounded-md px-2 text-small transition-colors hover:bg-surface-3 max-[899px]:h-10 max-[899px]:pr-11",
          active && "bg-brand-soft font-medium text-text hover:bg-brand-soft",
        )}
        title={s.title}
      >
        <StatusDot status={s.status} hasRun={s.last_seq > 0} />
        <span className="min-w-0 flex-1 truncate">{title}</span>
        {/* The delete button takes the time's place on hover or focus (always shown below 900 px, plan 7.10). */}
        <span className="shrink-0 text-caption text-text-muted tabular-nums min-[900px]:group-focus-within/row:invisible min-[900px]:group-hover/row:invisible">
          {relativeTime(s.updated_at)}
        </span>
      </Link>
      <button
        type="button"
        onClick={() => onDelete(s)}
        aria-label={`Delete session ${title}`}
        title="Delete session"
        className={cn(
          "absolute top-1/2 right-1 inline-flex size-6 -translate-y-1/2 items-center justify-center rounded-md text-text-muted transition-colors",
          "hover:bg-danger-soft hover:text-danger-text focus-visible:opacity-100",
          "min-[900px]:opacity-0 min-[900px]:group-focus-within/row:opacity-100 min-[900px]:group-hover/row:opacity-100",
          "max-[899px]:size-10",
        )}
      >
        <Trash2 className="size-3.5 max-[899px]:size-4" aria-hidden />
      </button>
    </li>
  );
}

function DeleteSessionDialog({
  session,
  activeId,
  onClose,
}: {
  session: Session | null;
  activeId?: string;
  onClose: () => void;
}) {
  const del = useDeleteSession();
  const router = useRouter();
  return (
    <AlertDialog open={Boolean(session)} onOpenChange={(o) => !o && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Delete “{session?.title || "New session"}”?</AlertDialogTitle>
          <AlertDialogDescription>
            The conversation and the session&apos;s branch are deleted. The project stays. This cannot be undone.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            disabled={del.isPending}
            onClick={async (e) => {
              e.preventDefault();
              if (!session) return;
              try {
                await del.mutateAsync(session.id);
                toast.success("Session deleted");
                onClose();
                if (session.id === activeId) router.push("/");
              } catch (err) {
                toast.error(errorMessage(err));
              }
            }}
          >
            {del.isPending ? "Deleting..." : "Delete session"}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

function ProjectGroup({
  project,
  activeId,
  onNavigate,
  onDelete,
}: {
  project: Project;
  activeId?: string;
  onNavigate?: () => void;
  onDelete: OnDelete;
}) {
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
            <SessionRow key={s.id} s={s} active={s.id === activeId} onNavigate={onNavigate} onDelete={onDelete} />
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

/**
 * Sessions grouped by project, newest first (plan 7.4); a flat result list while searching. Sessions with no project
 * of their own come first, in a "No project" group (ADR 0038).
 */
export function SessionList({ query, onNavigate }: { query: string; onNavigate?: () => void }) {
  const params = useParams<{ sessionId?: string }>();
  const projects = useProjects();
  const noProject = useNoProject();
  const search = useSearchSessions(query);
  const activeId = params?.sessionId;
  const [toDelete, setToDelete] = useState<Session | null>(null);
  const dialog = <DeleteSessionDialog session={toDelete} activeId={activeId} onClose={() => setToDelete(null)} />;

  if (query.trim()) {
    const items = search.data?.items ?? [];
    return (
      <div aria-live="polite">
        {dialog}
        {search.isPending ? (
          <ListSkeleton rows={3} />
        ) : items.length ? (
          <ul className="space-y-0.5">
            {items.map((s) => (
              <SessionRow key={s.id} s={s} active={s.id === activeId} onNavigate={onNavigate} onDelete={setToDelete} />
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
  const chat = noProject.data ?? null;
  if (!list.length && !chat) {
    return (
      <div className="flex flex-col items-start gap-1 px-2 py-3 text-small text-text-muted">
        <FolderGit2 className="size-4" aria-hidden />
        <p>No sessions yet. Create a project, then describe what to build.</p>
      </div>
    );
  }
  return (
    <>
      {dialog}
      <ul className="space-y-2">
        {chat && <ProjectGroup project={chat} activeId={activeId} onNavigate={onNavigate} onDelete={setToDelete} />}
        {list.map((p) => (
          <ProjectGroup key={p.id} project={p} activeId={activeId} onNavigate={onNavigate} onDelete={setToDelete} />
        ))}
      </ul>
    </>
  );
}
