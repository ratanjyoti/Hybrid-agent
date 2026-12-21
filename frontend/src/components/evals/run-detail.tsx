"use client";

import { AlertTriangle, ArrowLeft, CheckCircle2, CircleDashed, FileText, XCircle } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";

import { ErrorState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { errorMessage } from "@/lib/api/client";
import { isEvalActive, useCancelEval, useEvalRun, type EvalResult, type EvalRunDetail } from "@/lib/api/hooks";
import { usd } from "@/lib/format";
import { cn } from "@/lib/utils";

import { PROFILE_TEXT } from "./new-run-dialog";
import { RunStatus } from "./run-status";

interface Metrics {
  profile: string;
  tasks: number;
  resolved: number;
  resolve_rate: number;
  resolve_rate_ci?: [number, number] | null; // missing in runs summarised before 2026-12-14
  cost_usd: number;
  cost_per_task: number;
  cost_per_resolved: number | null;
  latency_p50_s: number | null;
  latency_p90_s: number | null;
  escalation_rate: number;
  frontier_token_share: number;
  false_pass_rate: number;
  skipped: number;
  errors: number;
}

interface Comparison {
  profile_a: string;
  profile_b: string;
  pairs: number;
  both: number;
  only_a: number;
  only_b: number;
  neither: number;
  resolve_rate_a: number;
  resolve_rate_b: number;
  diff: number;
  diff_ci: [number, number] | null;
  p_value: number;
  cost_a: number;
  cost_b: number;
  cost_ratio: number | null;
  cost_ratio_ci: [number, number] | null;
  margin: number;
  non_inferior: boolean | null;
}

const name = (p: string) => PROFILE_TEXT[p] ?? p;
const pct = (v: number | null | undefined) => (v == null ? "-" : `${Math.round(v * 100)} %`);
const secs = (v: number | null | undefined) => (v == null ? "-" : v >= 90 ? `${(v / 60).toFixed(1)} min` : `${Math.round(v)} s`);
const points = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : "±"}${Math.abs(v * 100).toFixed(1)}`;

const ROWS: { label: string; value: (m: Metrics) => string; hint?: string }[] = [
  { label: "Resolved", value: (m) => `${m.resolved} of ${m.tasks} (${pct(m.resolve_rate)})`, hint: "Hidden tests pass" },
  {
    label: "Resolve rate, 95 % CI",
    value: (m) => (m.resolve_rate_ci ? `${pct(m.resolve_rate_ci[0])} to ${pct(m.resolve_rate_ci[1])}` : "-"),
    hint: "Wilson interval: with few tasks it is wide",
  },
  { label: "Cost", value: (m) => usd(m.cost_usd, 4) },
  { label: "Cost per task", value: (m) => usd(m.cost_per_task, 4) },
  { label: "Cost per resolved task", value: (m) => (m.cost_per_resolved == null ? "-" : usd(m.cost_per_resolved, 4)) },
  { label: "Latency p50 / p90", value: (m) => `${secs(m.latency_p50_s)} / ${secs(m.latency_p90_s)}` },
  { label: "Escalation rate", value: (m) => pct(m.escalation_rate), hint: "Tasks with at least one escalation" },
  { label: "Frontier token share", value: (m) => pct(m.frontier_token_share) },
  {
    label: "False-pass rate",
    value: (m) => pct(m.false_pass_rate),
    hint: "The session's own checks passed but the hidden tests failed",
  },
  { label: "Skipped", value: (m) => String(m.skipped + m.errors) },
];

function MetricsTable({ run, metrics }: { run: EvalRunDetail; metrics: Record<string, Metrics> }) {
  return (
    <section aria-labelledby="metrics-h" className="space-y-2 rounded-xl border bg-surface p-4">
      <h2 id="metrics-h" className="text-body font-medium">
        Metrics per profile
      </h2>
      <div className="relative overflow-x-auto">
        <table
          // Two profiles fit a phone; three need the sideways scroll.
          className={cn("w-full text-small tabular-nums", run.profiles.length > 2 && "min-w-[480px]")}
          data-testid="eval-metrics"
        >
          <thead>
            <tr className="text-left text-caption text-text-muted">
              <th className="py-2 pr-3 font-medium">Metric</th>
              {run.profiles.map((p) => (
                <th key={p} className="py-2 pr-3 text-right font-medium">
                  {name(p)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ROWS.map((row) => (
              <tr key={row.label} className="border-t">
                <th scope="row" className="py-2 pr-3 text-left font-normal text-text-muted">
                  {row.label}
                  {row.hint && <span className="sr-only"> ({row.hint})</span>}
                </th>
                {run.profiles.map((p) => (
                  <td key={p} className="py-2 pr-3 text-right whitespace-nowrap">
                    {metrics[p] ? row.value(metrics[p]) : "-"}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="space-y-0.5 rounded-lg border bg-background p-3">
      <p className="text-caption text-text-muted">{label}</p>
      <p className="text-section font-semibold tabular-nums">{value}</p>
      {sub && <p className="text-caption text-text-muted tabular-nums">{sub}</p>}
    </div>
  );
}

function ComparisonCard({ c }: { c: Comparison }) {
  const a = name(c.profile_a);
  const b = name(c.profile_b);
  const reading =
    c.non_inferior == null
      ? "Not enough pairs for a reading yet."
      : c.non_inferior
        ? `${a} is not worse than ${b} by more than ${Math.round(c.margin * 100)} points (the lower end of the 95 % interval is above −${Math.round(c.margin * 100)}).`
        : `Non-inferiority is not shown: the 95 % interval reaches below −${Math.round(c.margin * 100)} points.`;
  return (
    <section aria-labelledby="cmp-h" className="space-y-3 rounded-xl border bg-surface p-4" data-testid="eval-comparison">
      <h2 id="cmp-h" className="text-body font-medium">
        Paired comparison: {a} vs {b}
      </h2>
      <div className="grid gap-3 sm:grid-cols-3">
        <Stat
          label="Resolve-rate difference"
          value={`${points(c.diff)} points`}
          sub={c.diff_ci ? `95 % CI ${points(c.diff_ci[0])} to ${points(c.diff_ci[1])}` : "no interval yet"}
        />
        <Stat label="McNemar exact p" value={c.p_value.toFixed(3)} sub={`${c.only_a + c.only_b} discordant pairs`} />
        <Stat
          label={`Cost ratio ${a} / ${b}`}
          value={c.cost_ratio == null ? "-" : `${c.cost_ratio.toFixed(2)}×`}
          sub={
            c.cost_ratio_ci
              ? `95 % CI ${c.cost_ratio_ci[0].toFixed(2)} to ${c.cost_ratio_ci[1].toFixed(2)}`
              : `${usd(c.cost_a, 4)} vs ${usd(c.cost_b, 4)}`
          }
        />
      </div>
      <table className="w-full max-w-md text-small tabular-nums" aria-label="Outcomes per pair">
        <thead>
          <tr className="text-caption text-text-muted">
            <th className="py-1.5 text-left font-medium" />
            <th className="py-1.5 text-right font-medium">{b} resolved</th>
            <th className="py-1.5 text-right font-medium">{b} not resolved</th>
          </tr>
        </thead>
        <tbody>
          <tr className="border-t">
            <th scope="row" className="py-1.5 text-left font-normal text-text-muted">
              {a} resolved
            </th>
            <td className="py-1.5 text-right">{c.both}</td>
            <td className="py-1.5 text-right">{c.only_a}</td>
          </tr>
          <tr className="border-t">
            <th scope="row" className="py-1.5 text-left font-normal text-text-muted">
              {a} not resolved
            </th>
            <td className="py-1.5 text-right">{c.only_b}</td>
            <td className="py-1.5 text-right">{c.neither}</td>
          </tr>
        </tbody>
      </table>
      <p className="text-small">{reading}</p>
      {c.pairs < 90 && (
        <p className="flex items-start gap-1.5 text-caption text-text-muted">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
          {c.pairs} pairs: about 90 are needed to detect a 10-point difference, so treat this as a smoke test.
        </p>
      )}
    </section>
  );
}

function Cell({ r, finished }: { r: EvalResult | undefined; finished: boolean }) {
  if (!r && finished) {
    // The run ended (failed, stopped) before this item started: it will not run.
    return (
      <span className="inline-flex items-center gap-1 text-text-muted" data-testid="eval-cell" data-result="not_run">
        <CircleDashed className="size-3.5" aria-hidden /> Not run
      </span>
    );
  }
  if (!r) return <span className="text-text-muted">waiting</span>;
  const kind = r.status === "skipped" ? "skipped" : r.status === "error" ? "error" : r.resolved ? "pass" : "fail";
  const view = {
    pass: { icon: CheckCircle2, text: "Resolved", cls: "text-success-text" },
    fail: { icon: XCircle, text: "Not resolved", cls: "text-danger-text" },
    skipped: { icon: CircleDashed, text: "Skipped", cls: "text-text-muted" },
    error: { icon: AlertTriangle, text: "Error", cls: "text-warning-text" },
  }[kind];
  const Icon = view.icon;
  const body = (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5" data-testid="eval-cell" data-result={kind}>
      <span className={cn("inline-flex items-center gap-1", view.cls)}>
        <Icon className="size-3.5" aria-hidden /> {view.text}
      </span>
      {kind !== "skipped" && <span className="text-caption text-text-muted tabular-nums">{usd(r.cost_usd, 4)}</span>}
      {r.false_pass && <span className="rounded-full bg-warning-soft px-1.5 text-caption text-warning-text">false pass</span>}
      {r.session_id && (
        <Link href={`/s/${r.session_id}`} className="text-caption text-brand-text hover:underline">
          Session
        </Link>
      )}
    </span>
  );
  if (!r.error || kind === "pass") return body;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="cursor-help">
          {body}
        </span>
      </TooltipTrigger>
      <TooltipContent className="max-w-sm whitespace-pre-wrap font-mono text-caption">{r.error.slice(-600)}</TooltipContent>
    </Tooltip>
  );
}

function TaskMatrix({ run }: { run: EvalRunDetail }) {
  const ids = run.tasks.length ? run.tasks.map((t) => t.id) : [...new Set(run.results.map((r) => r.task_ref))].sort();
  const info = Object.fromEntries(run.tasks.map((t) => [t.id, t]));
  const reps = Array.from({ length: run.repeats }, (_, i) => i);
  const finished = !isEvalActive(run.status);
  return (
    <section aria-labelledby="tasks-h" className="space-y-2 rounded-xl border bg-surface p-4">
      <h2 id="tasks-h" className="text-body font-medium">
        Per task
      </h2>
      <div className="relative overflow-x-auto">
        <table className="w-full min-w-[720px] text-small" data-testid="eval-matrix">
          <thead>
            <tr className="text-left text-caption text-text-muted">
              <th className="py-2 pr-3 font-medium">Task</th>
              {run.profiles.map((p) => (
                <th key={p} className="py-2 pr-3 font-medium">
                  {name(p)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ids.flatMap((id) =>
              reps.map((rep) => (
                <tr key={`${id}-${rep}`} className="border-t align-top" data-testid="eval-task-row">
                  <td className="max-w-[340px] py-2 pr-3">
                    <p className="font-medium">
                      {id}
                      {run.repeats > 1 && <span className="text-text-muted"> #{rep + 1}</span>}
                      {info[id] && <span className="ml-2 text-caption font-normal text-text-muted">{info[id].difficulty}</span>}
                    </p>
                    {info[id] && <p className="line-clamp-2 text-caption text-text-muted">{info[id].prompt}</p>}
                  </td>
                  {run.profiles.map((p) => (
                    <td key={p} className="py-2 pr-3">
                      <Cell
                        r={run.results.find((r) => r.task_ref === id && r.profile === p && r.repeat === rep)}
                        finished={finished}
                      />
                    </td>
                  ))}
                </tr>
              )),
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** Run detail `/evals/[id]` (plan 15): metrics per profile, paired comparison, per-task matrix, report. */
export function RunDetail({ runId }: { runId: string }) {
  const run = useEvalRun(runId);
  const cancel = useCancelEval();
  if (run.isPending) return <ListSkeleton rows={4} />;
  if (run.isError) return <ErrorState message={errorMessage(run.error)} onRetry={() => run.refetch()} />;
  const r = run.data;
  const summary = r.summary as { metrics?: Record<string, Metrics>; comparisons?: Comparison[]; partial?: boolean; error?: string };
  const active = isEvalActive(r.status);
  return (
    <div className="flex-1 overflow-y-auto" data-testid="eval-run-detail">
      <div className="mx-auto w-full max-w-[1200px] space-y-5 px-4 py-8 min-[900px]:px-8">
        <Link href="/evals" className="inline-flex items-center gap-1 text-small text-text-muted hover:text-text">
          <ArrowLeft className="size-3.5" aria-hidden /> Evals
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-title font-semibold">{r.name}</h1>
          <RunStatus status={r.status} />
          <div className="ml-auto flex gap-2">
            {active && (
              <Button
                variant="outline"
                disabled={r.status === "cancelling" || cancel.isPending}
                onClick={() =>
                  cancel.mutate(r.id, {
                    onSuccess: () => toast.success("The run stops after the current task"),
                    onError: (err) => toast.error(errorMessage(err)),
                  })
                }
              >
                Stop run
              </Button>
            )}
            <Button variant="outline" asChild>
              <a href={`/api/v1/evals/${r.id}/report`} target="_blank" rel="noreferrer">
                <FileText className="size-4" aria-hidden /> Report
              </a>
            </Button>
          </div>
        </div>
        <p className="text-small text-text-muted">
          {r.profiles.map(name).join(" vs ")} · {r.limit} {r.limit === 1 ? "task" : "tasks"} × {r.repeats} ·{" "}
          {r.llm_mode === "fake" ? "demo mode" : "real models"} ·{" "}
          <span className="tabular-nums">
            {r.done} of {r.total} done · {usd(r.cost_usd, 4)} of the {usd(r.max_usd)} cap (estimate {usd(r.estimate_usd)})
          </span>
          {summary.partial && " · partial results"}
        </p>
        {summary.error && (
          <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-small text-danger-text">
            {summary.error}
          </p>
        )}
        {summary.metrics && <MetricsTable run={r} metrics={summary.metrics} />}
        {(summary.comparisons ?? []).map((c) => (
          <ComparisonCard key={`${c.profile_a}-${c.profile_b}`} c={c} />
        ))}
        <TaskMatrix run={r} />
      </div>
    </div>
  );
}
