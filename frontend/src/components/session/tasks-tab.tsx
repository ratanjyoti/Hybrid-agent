"use client";

import { CheckCircle2, ChevronRight, CircleDashed, CircleSlash, ListChecks, Loader2, Undo2, XCircle } from "lucide-react";
import { useState } from "react";

import { EmptyState, ErrorState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { errorMessage } from "@/lib/api/client";
import { usePlan, useTaskDetail, useTasks, type Task } from "@/lib/api/hooks";
import { usd } from "@/lib/format";
import { cn } from "@/lib/utils";

const STATUS: Record<string, { icon: typeof Loader2; label: string; cls: string }> = {
  pending: { icon: CircleDashed, label: "Pending", cls: "text-text-muted" },
  ready: { icon: CircleDashed, label: "Ready", cls: "text-text-muted" },
  running: { icon: Loader2, label: "Running", cls: "text-info-text" },
  verifying: { icon: Loader2, label: "Verifying", cls: "text-info-text" },
  passed: { icon: CheckCircle2, label: "Passed", cls: "text-success-text" },
  done: { icon: CheckCircle2, label: "Done", cls: "text-success-text" },
  failed: { icon: XCircle, label: "Failed", cls: "text-danger-text" },
  blocked: { icon: XCircle, label: "Blocked", cls: "text-warning-text" },
  skipped: { icon: CircleSlash, label: "Skipped", cls: "text-text-muted" },
  cancelled: { icon: CircleSlash, label: "Cancelled", cls: "text-text-muted" },
  interrupted: { icon: CircleSlash, label: "Interrupted", cls: "text-warning-text" },
  undone: { icon: Undo2, label: "Undone", cls: "text-text-muted" },
};

const STAGE_CLS: Record<string, string> = {
  passed: "text-success-text",
  failed: "text-danger-text",
  skipped: "text-text-muted",
  error: "text-danger-text",
};

const TIER_CLS: Record<string, string> = {
  frontier: "bg-brand-soft text-brand-text",
  open: "bg-surface-3 text-text",
};

function ModelChip({ name, tier }: { name: string; tier?: string | null }) {
  return (
    <span
      className={cn("inline-flex items-center gap-1 rounded-full px-1.5 text-caption", TIER_CLS[tier ?? ""] ?? "bg-surface-3 text-text")}
      data-testid="task-model"
    >
      {name}
      {tier && <span className="text-text-muted">· {tier}</span>}
    </span>
  );
}

function TaskDetail({ sessionId, taskId }: { sessionId: string; taskId: string }) {
  const q = useTaskDetail(sessionId, taskId);
  if (q.isPending) return <ListSkeleton rows={2} />;
  if (q.isError) return <p className="text-small text-danger-text">{errorMessage(q.error)}</p>;
  const d = q.data;
  const acceptance = (d.acceptance ?? []) as { kind?: string; value?: string }[];
  return (
    <div className="mt-2 space-y-3 border-t pt-2 text-small" data-testid="task-detail">
      {d.reason && (
        <div>
          <p className="text-caption font-medium text-text-muted">Why this model</p>
          <p>
            {d.reason}
            {d.rule_id && <span className="ml-1 font-mono text-caption text-text-muted">({d.rule_id})</span>}
          </p>
        </div>
      )}
      {acceptance.length > 0 && (
        <div>
          <p className="text-caption font-medium text-text-muted">Acceptance checks</p>
          <ul className="space-y-0.5">
            {acceptance.map((a, i) => (
              <li key={i} className="font-mono text-code break-all">
                {a.value}
              </li>
            ))}
          </ul>
        </div>
      )}
      {d.verifications.length > 0 && (
        <div>
          <p className="text-caption font-medium text-text-muted">Checks run</p>
          <ul className="space-y-0.5">
            {d.verifications.map((v, i) => (
              <li key={i} className="flex gap-2">
                <span className={cn("w-14 shrink-0", STAGE_CLS[v.status] ?? "")}>{v.status}</span>
                <span className="w-20 shrink-0 text-text-muted">{v.stage}</span>
                <span className="min-w-0 truncate font-mono text-code" title={v.command}>
                  {v.command || "-"}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {d.escalations.length > 0 && (
        <div>
          <p className="text-caption font-medium text-text-muted">Escalations</p>
          <ul className="space-y-1">
            {d.escalations.map((e, i) => (
              <li key={i}>
                <span className="font-mono text-caption">{e.trigger}</span> {e.from_model ?? "?"} → {e.to_model ?? "stop"}
                {e.reason && <span className="block text-text-muted">{e.reason}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {d.runs.length > 0 && (
        <div>
          <p className="text-caption font-medium text-text-muted">Model runs</p>
          <ul className="space-y-0.5">
            {d.runs.map((r) => (
              <li key={r.id} className="flex flex-wrap gap-x-2">
                <span>{r.model_name ?? r.model_id}</span>
                <span className="text-text-muted">{r.role.replace(/_/g, " ")}</span>
                <span className="text-text-muted">
                  {r.steps} {r.steps === 1 ? "step" : "steps"}
                </span>
                <span className="tabular-nums text-text-muted">{usd(r.cost_usd)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function TaskRow({ sessionId, t }: { sessionId: string; t: Task }) {
  const [open, setOpen] = useState(false);
  const s = STATUS[t.status] ?? STATUS.pending;
  const Icon = s.icon;
  return (
    <li className="rounded-lg border bg-surface px-3 py-2.5" data-testid="task-row" data-status={t.status}>
      <button
        type="button"
        className="flex w-full items-start gap-2 text-left"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <ChevronRight className={cn("mt-1 size-3.5 shrink-0 text-text-muted transition-transform", open && "rotate-90")} aria-hidden />
        <span className="w-5 shrink-0 pt-0.5 text-caption text-text-muted tabular-nums">{t.seq}</span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-body font-medium" title={t.title}>
            {t.title}
          </span>
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1 text-caption text-text-muted">
            <span className={cn("inline-flex items-center gap-1", s.cls)}>
              <Icon className={cn("size-3.5", Icon === Loader2 && "animate-spin")} aria-hidden /> {s.label}
            </span>
            {t.model_id && <ModelChip name={t.model_name ?? t.model_id} tier={t.model_tier} />}
            <span>
              {t.attempts} {t.attempts === 1 ? "attempt" : "attempts"}
            </span>
            <span className="tabular-nums" data-testid="task-cost">
              {usd(t.cost_usd)}
            </span>
          </span>
        </span>
      </button>
      {t.summary && <p className="mt-1 pl-12 text-small text-text-muted">{t.summary}</p>}
      {open && (
        <div className="pl-12">
          <TaskDetail sessionId={sessionId} taskId={t.id} />
        </div>
      )}
    </li>
  );
}

/** Tasks tab (plan 7.4 / M7): plan title, then per task status, model, attempts, cost; expand for checks and routing. */
export function TasksTab({ sessionId }: { sessionId: string }) {
  const tasks = useTasks(sessionId);
  const plan = usePlan(sessionId);
  if (tasks.isPending) return <div className="p-3"><ListSkeleton rows={3} /></div>;
  if (tasks.isError)
    return (
      <div className="p-3">
        <ErrorState message={errorMessage(tasks.error)} onRetry={() => tasks.refetch()} />
      </div>
    );
  if (!tasks.data.length)
    return <EmptyState icon={ListChecks} title="No tasks yet" description="Each build request becomes a task with its own model, checks and cost." />;
  const planId = plan.data?.status === "approved" ? plan.data.id : null;
  const inPlan = planId ? tasks.data.filter((t) => t.plan_id === planId) : [];
  const total = tasks.data.reduce((sum, t) => sum + Number(t.cost_usd), 0);
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-baseline justify-between gap-2 border-b px-3 py-2 text-small">
        <span className="min-w-0 truncate font-medium" title={inPlan.length ? plan.data?.title : undefined}>
          {inPlan.length ? plan.data?.title : `${tasks.data.length} ${tasks.data.length === 1 ? "task" : "tasks"}`}
        </span>
        <span className="shrink-0 tabular-nums text-text-muted">{usd(total)}</span>
      </div>
      <ol className="min-h-0 flex-1 space-y-1 overflow-y-auto p-2">
        {tasks.data.map((t) => (
          <TaskRow key={t.id} sessionId={sessionId} t={t} />
        ))}
      </ol>
    </div>
  );
}
