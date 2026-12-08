"use client";

import { ListChecks, Loader2 } from "lucide-react";

import { useUi } from "@/lib/store/ui";
import { modelNames, type TranscriptState } from "@/lib/transcript/reducer";

const ACTIVE = new Set(["running", "verifying"]);

/** Progress strip (plan 7.5 / M7): "Task N of M · title · model" while a plan runs; opens the Tasks tab. */
export function ProgressStrip({ state }: { state: TranscriptState }) {
  const openTab = useUi((s) => s.openTab);
  const planId = state.plan?.plan_id ?? state.plan?.id;
  const planned = Object.values(state.tasks).filter((t) => planId && t.plan_id === planId);
  const current = planned.find((t) => ACTIVE.has(String(t.status)));
  if (!current) return null;
  const planTasks = state.plan?.tasks;
  const total = Array.isArray(planTasks) ? planTasks.length : planned.length;
  const order = planned.map((t) => Number(t.seq)).sort((a, b) => a - b);
  const n = order.indexOf(Number(current.seq)) + 1;
  const names = modelNames(state);
  const model = current.model_id ? names[String(current.model_id)] ?? String(current.model_id) : null;
  return (
    <button
      type="button"
      onClick={() => openTab("tasks")}
      className="mb-2 flex w-full min-w-0 items-center gap-2 rounded-lg border bg-surface px-3 py-1.5 text-left text-small hover:bg-surface-2"
      data-testid="progress-strip"
      aria-label={`Task ${n} of ${total}: ${String(current.title)}. Open the Tasks tab`}
    >
      <Loader2 className="size-3.5 shrink-0 animate-spin text-info-text" aria-hidden />
      <span className="shrink-0 font-medium tabular-nums">
        Task {n} of {Math.max(total, n)}
      </span>
      <span className="min-w-0 truncate text-text-muted">· {String(current.title)}</span>
      {model && <span className="hidden shrink-0 text-text-muted sm:inline">· {model}</span>}
      <ListChecks className="ml-auto size-3.5 shrink-0 text-text-muted" aria-hidden />
    </button>
  );
}
