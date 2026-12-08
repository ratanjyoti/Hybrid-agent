"use client";

import { CheckCircle2, CircleDashed, CircleSlash, ListChecks, Loader2, Undo2, XCircle } from "lucide-react";

import { EmptyState, ErrorState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { errorMessage } from "@/lib/api/client";
import { useTasks } from "@/lib/api/hooks";
import { usd } from "@/lib/format";

const STATUS: Record<string, { icon: typeof Loader2; label: string; cls: string }> = {
  pending: { icon: CircleDashed, label: "Pending", cls: "text-text-muted" },
  ready: { icon: CircleDashed, label: "Ready", cls: "text-text-muted" },
  running: { icon: Loader2, label: "Running", cls: "text-info-text" },
  verifying: { icon: Loader2, label: "Verifying", cls: "text-info-text" },
  passed: { icon: CheckCircle2, label: "Passed", cls: "text-success-text" },
  done: { icon: CheckCircle2, label: "Done", cls: "text-success-text" },
  failed: { icon: XCircle, label: "Failed", cls: "text-danger-text" },
  skipped: { icon: CircleSlash, label: "Skipped", cls: "text-text-muted" },
  cancelled: { icon: CircleSlash, label: "Cancelled", cls: "text-text-muted" },
  interrupted: { icon: CircleSlash, label: "Interrupted", cls: "text-warning-text" },
  undone: { icon: Undo2, label: "Undone", cls: "text-text-muted" },
};

/** Tasks tab (plan 7.4): seq, title, status icon + text, model, attempts, cost. */
export function TasksTab({ sessionId }: { sessionId: string }) {
  const tasks = useTasks(sessionId);
  if (tasks.isPending) return <div className="p-3"><ListSkeleton rows={3} /></div>;
  if (tasks.isError)
    return (
      <div className="p-3">
        <ErrorState message={errorMessage(tasks.error)} onRetry={() => tasks.refetch()} />
      </div>
    );
  if (!tasks.data.length)
    return <EmptyState icon={ListChecks} title="No tasks yet" description="Each build request becomes a task with its own model, checks and cost." />;
  return (
    <ol className="space-y-1 overflow-y-auto p-2">
      {tasks.data.map((t) => {
        const s = STATUS[t.status] ?? STATUS.pending;
        const Icon = s.icon;
        return (
          <li key={t.id} className="rounded-lg border bg-surface px-3 py-2.5">
            <div className="flex items-start gap-2">
              <span className="w-5 shrink-0 pt-0.5 text-caption text-text-muted tabular-nums">{t.seq}</span>
              <div className="min-w-0 flex-1">
                <p className="truncate text-body font-medium" title={t.title}>
                  {t.title}
                </p>
                <p className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-caption text-text-muted">
                  <span className={`inline-flex items-center gap-1 ${s.cls}`}>
                    <Icon className={`size-3.5 ${Icon === Loader2 ? "animate-spin" : ""}`} aria-hidden /> {s.label}
                  </span>
                  {t.model_id && <span className="font-mono">{t.model_id}</span>}
                  <span>
                    {t.attempts} {t.attempts === 1 ? "attempt" : "attempts"}
                  </span>
                  <span className="tabular-nums">{usd(t.cost_usd)}</span>
                </p>
                {t.summary && <p className="mt-1 text-small text-text-muted">{t.summary}</p>}
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
