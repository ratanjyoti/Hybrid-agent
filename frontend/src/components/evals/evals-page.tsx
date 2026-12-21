"use client";

import { FlaskConical, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { EmptyState, ErrorState } from "@/components/common/empty-state";
import { TableSkeleton } from "@/components/common/skeletons";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/client";
import { useEvalRuns, type EvalRun } from "@/lib/api/hooks";
import { relativeTime, usd } from "@/lib/format";

import { NewRunDialog, PROFILE_TEXT } from "./new-run-dialog";
import { RunStatus } from "./run-status";

type Metrics = Record<string, { resolved: number; tasks: number; resolve_rate: number }>;

function resolveRates(run: EvalRun) {
  const m = (run.summary as { metrics?: Metrics }).metrics;
  if (!m) return <span className="text-text-muted">-</span>;
  return (
    <span className="flex flex-wrap gap-x-3">
      {run.profiles.map((p) => (
        <span key={p}>
          <span className="text-text-muted">{PROFILE_TEXT[p] ?? p}</span>{" "}
          <span className="tabular-nums">
            {m[p] ? `${m[p].resolved}/${m[p].tasks}` : "-"}
          </span>
        </span>
      ))}
    </span>
  );
}

/** Evals `/evals` (plan 7.4, 15): runs with dataset, status, progress, cost and resolve rates; New run. */
export function EvalsPage() {
  const runs = useEvalRuns();
  const [open, setOpen] = useState(false);
  const items = runs.data?.items ?? [];

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1200px] space-y-6 px-4 py-8 min-[900px]:px-8">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-title font-semibold">Evals</h1>
          <Button className="ml-auto" onClick={() => setOpen(true)}>
            <Plus className="size-4" aria-hidden /> New run
          </Button>
        </div>
        <p className="max-w-3xl text-small text-text-muted">
          An evaluation runs the same tasks under two routing profiles, checks each result with hidden tests and compares
          them pair by pair: resolve rate, cost, latency, escalations and false passes.
        </p>

        {runs.isPending ? (
          <TableSkeleton rows={3} />
        ) : runs.isError ? (
          <ErrorState message={errorMessage(runs.error)} onRetry={() => runs.refetch()} />
        ) : items.length === 0 ? (
          <div className="rounded-2xl border bg-surface">
            <EmptyState
              icon={FlaskConical}
              title="No evaluation runs yet"
              description="Start with the 10 sample tasks: hybrid against frontier only. In demo mode it costs nothing."
              action={
                <Button onClick={() => setOpen(true)}>
                  <Plus className="size-4" aria-hidden /> New run
                </Button>
              }
            />
          </div>
        ) : (
          <div className="relative overflow-x-auto rounded-xl border bg-surface">
            <table className="w-full min-w-[920px] text-small" data-testid="eval-runs">
              <thead>
                <tr className="text-left text-caption text-text-muted">
                  <th className="px-4 py-2.5 font-medium">Run</th>
                  <th className="px-4 py-2.5 font-medium">Dataset</th>
                  <th className="px-4 py-2.5 font-medium">Status</th>
                  <th className="px-4 py-2.5 font-medium">Progress</th>
                  <th className="px-4 py-2.5 font-medium">Resolved</th>
                  <th className="px-4 py-2.5 text-right font-medium">Cost</th>
                  <th className="px-4 py-2.5 text-right font-medium">Started</th>
                </tr>
              </thead>
              <tbody>
                {items.map((r) => (
                  <tr key={r.id} className="border-t" data-testid="eval-run-row">
                    <td className="px-4 py-2.5">
                      <Link href={`/evals/${r.id}`} className="font-medium hover:underline">
                        {r.name}
                      </Link>
                      <p className="text-caption text-text-muted">
                        {r.profiles.map((p) => PROFILE_TEXT[p] ?? p).join(" vs ")} · {r.llm_mode === "fake" ? "demo mode" : "real models"}
                      </p>
                    </td>
                    <td className="max-w-[180px] px-4 py-2.5">
                      <span className="block truncate font-mono text-caption" title={r.dataset}>
                        {r.dataset}
                      </span>
                    </td>
                    <td className="px-4 py-2.5">
                      <RunStatus status={r.status} />
                    </td>
                    <td className="px-4 py-2.5 tabular-nums">
                      {r.done} / {r.total}
                    </td>
                    <td className="px-4 py-2.5">{resolveRates(r)}</td>
                    <td className="px-4 py-2.5 text-right tabular-nums">
                      {usd(r.cost_usd, 4)} <span className="text-text-muted">of {usd(r.max_usd)}</span>
                    </td>
                    <td className="px-4 py-2.5 text-right text-text-muted">{relativeTime(r.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <NewRunDialog open={open} onOpenChange={setOpen} />
    </div>
  );
}
