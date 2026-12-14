"use client";

import { ArrowDown, ArrowUp, BarChart3, ChevronDown, Info } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip as ChartTooltip, XAxis, YAxis } from "recharts";

import { EmptyState, ErrorState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { errorMessage } from "@/lib/api/client";
import { LIVE_USAGE_MS, useProjects, useUsage, type Usage } from "@/lib/api/hooks";
import { usd } from "@/lib/format";
import { cn } from "@/lib/utils";

type Period = "7" | "30" | "custom";

const SERIES = [
  { key: "frontier", label: "Frontier", color: "var(--color-chart-1)" },
  { key: "open", label: "Open", color: "var(--color-chart-2)" },
  { key: "small", label: "Small", color: "var(--color-chart-3)" },
] as const;

/**
 * ADR 0036: the free open models cost $0, so a day of their work only shows as tokens or calls. ADR 0039: tokens
 * come first, so the chart shows the work whatever it cost.
 */
type Metric = "usd" | "tokens" | "calls";
const METRICS: { key: Metric; label: string; title: string }[] = [
  { key: "tokens", label: "Tokens", title: "Tokens per day" },
  { key: "calls", label: "Calls", title: "Model calls per day" },
  { key: "usd", label: "Spend", title: "Spend per day" },
];

const iso = (d: Date) => d.toISOString().slice(0, 10);
const daysAgo = (n: number) => {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - n);
  return iso(d);
};
const pct = (v: number | null | undefined) => (v == null ? "-" : `${Math.round(v * 100)} %`);
const num = (v: number) => v.toLocaleString("en-US");
/** 1234 -> "1,234", 1_234_567 -> "1.2M": token counts in KPI tiles. */
const tokens = (v: number) =>
  v >= 1_000_000 ? `${(v / 1_000_000).toFixed(1)}M` : v >= 10_000 ? `${Math.round(v / 1000)}k` : num(v);
/** 1,500,000 -> "1.5M", 250,000 -> "250k": exact, so a tick never reads like its neighbour. */
const compact = (v: number) => {
  const [div, unit] = v >= 1_000_000 ? [1_000_000, "M"] : v >= 1000 ? [1000, "k"] : [1, ""];
  return `${Number((v / div).toFixed(3))}${unit}`;
};

/**
 * Y-axis ticks at a round step (1, 2 or 5 x 10^n), all written with the same decimals: "$0.00 $0.05 $0.10 $0.15",
 * never "$0.14 $0.10 $0.070". Spend steps by at least a cent, so two decimals are always exact; calls and tokens step
 * by whole numbers.
 */
export function axisTicks(metric: Metric, max: number): { ticks: number[]; label: (v: number) => string } {
  const floor = metric === "usd" ? 0.01 : 1;
  let step = floor;
  if (max > 0) {
    const raw = max / 4;
    const mag = 10 ** Math.floor(Math.log10(raw));
    step = Math.max(floor, ([1, 2, 5, 10].find((n) => raw / mag <= n) ?? 10) * mag);
  }
  const ticks = Array.from({ length: Math.max(1, Math.ceil(max / step)) + 1 }, (_, i) => i * step);
  if (metric === "tokens") return { ticks, label: compact };
  if (metric === "calls") return { ticks, label: num };
  const d = step >= 1 ? 0 : 2;
  return { ticks, label: (v) => `$${v.toFixed(d)}` };
}
const shortDay = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });

function Kpi({ label, value, hint, sub }: { label: string; value: string; hint: string; sub?: string }) {
  return (
    <div className="space-y-1 rounded-xl border bg-surface p-4" data-testid="kpi">
      <div className="flex items-center gap-1 text-small text-text-muted">
        {label}
        <Tooltip>
          <TooltipTrigger asChild>
            <button type="button" className="rounded-full text-text-muted hover:text-text" aria-label={`About ${label}`}>
              <Info className="size-3.5" aria-hidden />
            </button>
          </TooltipTrigger>
          <TooltipContent>{hint}</TooltipContent>
        </Tooltip>
      </div>
      <p className="text-title font-semibold tabular-nums">{value}</p>
      {sub && <p className="text-caption text-text-muted">{sub}</p>}
    </div>
  );
}

/** One day's figure for a tier ("" is the day's total) in the chosen metric. */
function dayValue(r: Usage["by_day"][number] | undefined, metric: Metric, tier: string): number {
  if (!r) return 0;
  if (metric === "usd") return Number((tier ? r[`${tier}_usd` as "open_usd"] : r.total_usd) ?? 0);
  if (metric === "tokens") return tier ? r[`${tier}_tokens` as "open_tokens"] ?? 0 : r.tokens ?? 0;
  return tier ? r[`${tier}_calls` as "open_calls"] ?? 0 : r.calls ?? 0;
}

/** Fill the days without calls so the chart has one bar slot per day. */
function dayRows(u: Usage, metric: Metric) {
  const byDay = new Map(u.by_day.map((d) => [d.day, d]));
  const rows = [];
  for (let d = new Date(`${u.start}T00:00:00Z`); iso(d) <= u.end; d.setUTCDate(d.getUTCDate() + 1)) {
    const r = byDay.get(iso(d));
    rows.push({
      day: iso(d),
      frontier: dayValue(r, metric, "frontier"),
      open: dayValue(r, metric, "open"),
      small: dayValue(r, metric, "small"),
      total: dayValue(r, metric, ""),
    });
  }
  return rows;
}

type DayRow = ReturnType<typeof dayRows>[number];

/** Exact figures for tooltips and the table. */
function fmt(metric: Metric, v: number): string {
  return metric === "usd" ? usd(v, 4) : num(v);
}


function ChartTip({ active, payload, metric }: { active?: boolean; payload?: { payload: DayRow }[]; metric: Metric }) {
  if (!active || !payload?.length) return null;
  const r = payload[0].payload;
  return (
    <div className="space-y-1 rounded-lg border bg-surface px-3 py-2 text-small shadow-[var(--shadow-menu)]">
      <p className="font-medium">{shortDay(r.day)}</p>
      {SERIES.map((s) => (
        <p key={s.key} className="flex items-center gap-2 tabular-nums">
          <span className="size-2.5 rounded-sm" style={{ background: s.color }} aria-hidden />
          <span className="text-text-muted">{s.label}</span>
          <span className="ml-auto">{fmt(metric, r[s.key])}</span>
        </p>
      ))}
      <p className="border-t pt-1 font-medium tabular-nums">Total {fmt(metric, r.total)}</p>
    </div>
  );
}

function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: readonly (readonly [T, string])[];
  onChange: (v: T) => void;
}) {
  return (
    <div className="inline-flex rounded-lg border bg-surface p-0.5" role="radiogroup" aria-label={label}>
      {options.map(([v, text]) => (
        <button
          key={v}
          type="button"
          role="radio"
          aria-checked={value === v}
          onClick={() => onChange(v)}
          className={cn(
            "h-7 rounded-md px-3 text-small text-text-muted transition-colors hover:text-text",
            value === v && "bg-surface-3 font-medium text-text",
          )}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

function DayChart({ u }: { u: Usage }) {
  const [metric, setMetric] = useState<Metric>("tokens");
  const rows = useMemo(() => dayRows(u, metric), [u, metric]);
  const y = useMemo(() => axisTicks(metric, Math.max(0, ...rows.map((r) => r.total))), [metric, rows]);
  const [table, setTable] = useState(false);
  const title = METRICS.find((m) => m.key === metric)!.title;
  const totals = SERIES.map((s) => ({
    ...s,
    total: rows.reduce((n, r) => n + r[s.key], 0),
  }));
  return (
    <section aria-labelledby="day-chart" className="space-y-3 rounded-xl border bg-surface p-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 id="day-chart" className="text-body font-medium">
          {title}
        </h2>
        <ul className="flex flex-wrap gap-x-4 gap-y-1 text-small" aria-label="Legend">
          {totals.map((s) => (
            <li key={s.key} className="flex items-center gap-1.5">
              <span className="size-2.5 rounded-sm" style={{ background: s.color }} aria-hidden />
              {s.label}{" "}
              <span className="text-text-muted tabular-nums">
                {metric === "usd" ? usd(s.total) : metric === "tokens" ? tokens(s.total) : num(s.total)}
              </span>
            </li>
          ))}
        </ul>
        <div className="ml-auto flex items-center gap-2">
          <Segmented
            label="Chart shows"
            value={metric}
            options={METRICS.map((m) => [m.key, m.label] as const)}
            onChange={setMetric}
          />
          <Button size="xs" variant="ghost" onClick={() => setTable((t) => !t)} aria-pressed={table}>
            {table ? "Show chart" : "Show as table"}
          </Button>
        </div>
      </div>
      {table ? (
        <div className="max-h-80 overflow-auto">
          <table className="w-full text-small tabular-nums" data-testid="spend-table">
            <thead className="text-left text-text-muted">
              <tr>
                <th className="py-1 font-medium">Day</th>
                {SERIES.map((s) => (
                  <th key={s.key} className="py-1 text-right font-medium">
                    {s.label}
                  </th>
                ))}
                <th className="py-1 text-right font-medium">Total</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.day} className="border-t">
                  <td className="py-1">{shortDay(r.day)}</td>
                  {SERIES.map((s) => (
                    <td key={s.key} className="py-1 text-right">
                      {fmt(metric, r[s.key])}
                    </td>
                  ))}
                  <td className="py-1 text-right">{fmt(metric, r.total)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="h-64" role="img" aria-label={`${title}, ${rows.length} days. Use "Show as table" for the numbers.`}>
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barCategoryGap="20%">
              <CartesianGrid vertical={false} stroke="var(--border)" strokeWidth={1} />
              <XAxis
                dataKey="day"
                tickFormatter={shortDay}
                tick={{ fill: "var(--text-muted)", fontSize: 12 }}
                axisLine={{ stroke: "var(--border)" }}
                tickLine={false}
                minTickGap={16}
              />
              <YAxis
                ticks={y.ticks}
                domain={[0, y.ticks[y.ticks.length - 1]]}
                interval={0}
                tickFormatter={y.label}
                tick={{ fill: "var(--text-muted)", fontSize: 12 }}
                axisLine={false}
                tickLine={false}
                width={60}
              />
              <ChartTooltip content={<ChartTip metric={metric} />} cursor={{ fill: "var(--surface-2)" }} />
              {SERIES.map((s, i) => (
                <Bar
                  key={s.key}
                  dataKey={s.key}
                  stackId={metric}
                  fill={s.color}
                  stroke="var(--surface)"
                  strokeWidth={2}
                  radius={i === SERIES.length - 1 ? [4, 4, 0, 0] : 0}
                  isAnimationActive={false}
                  name={s.label}
                />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </section>
  );
}

type SortDir = "asc" | "desc";

function useSorted<T>(rows: T[], initial: keyof T) {
  const [key, setKey] = useState<keyof T>(initial);
  const [dir, setDir] = useState<SortDir>("desc");
  const sorted = useMemo(() => {
    const out = rows.slice();
    out.sort((a, b) => {
      const x = a[key];
      const y = b[key];
      const nx = typeof x === "string" && !Number.isNaN(Number(x)) ? Number(x) : x;
      const ny = typeof y === "string" && !Number.isNaN(Number(y)) ? Number(y) : y;
      const c = nx! < ny! ? -1 : nx! > ny! ? 1 : 0;
      return dir === "asc" ? c : -c;
    });
    return out;
  }, [rows, key, dir]);
  const toggle = (k: keyof T) => {
    if (k === key) setDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setKey(k);
      setDir("desc");
    }
  };
  return { sorted, key, dir, toggle };
}

function SortHead<T>({
  label,
  k,
  s,
  right,
}: {
  label: string;
  k: keyof T;
  s: { key: keyof T; dir: SortDir; toggle: (k: keyof T) => void };
  right?: boolean;
}) {
  const active = s.key === k;
  return (
    <th
      className={cn("py-2 font-medium", right && "pl-4 text-right")}
      aria-sort={active ? (s.dir === "asc" ? "ascending" : "descending") : "none"}
    >
      <button
        type="button"
        onClick={() => s.toggle(k)}
        className={cn("inline-flex items-center gap-1 hover:text-text", active && "text-text")}
      >
        {label}
        {active && (s.dir === "asc" ? <ArrowUp className="size-3" aria-hidden /> : <ArrowDown className="size-3" aria-hidden />)}
      </button>
    </th>
  );
}

const PAGE = 20;

/** One Tokens column (ADR 0039): input + cached + output, the same count as the Tokens tile. */
function ModelsTable({ u }: { u: Usage }) {
  const rows = useMemo(
    () => u.by_model.map((m) => ({ ...m, tokens: m.input_tokens + m.cached_tokens + m.output_tokens })),
    [u.by_model],
  );
  const s = useSorted(rows, "tokens");
  return (
    <section aria-labelledby="by-model" className="space-y-2 rounded-xl border bg-surface p-4">
      <h2 id="by-model" className="text-body font-medium">
        By model
      </h2>
      <div className="relative overflow-x-auto">
        <table className="w-full min-w-[300px] text-small tabular-nums" data-testid="usage-models">
          <thead className="text-left text-text-muted">
            <tr>
              <SortHead label="Model" k="display_name" s={s} />
              <SortHead label="Calls" k="calls" s={s} right />
              <SortHead label="Tokens" k="tokens" s={s} right />
              <SortHead label="Cost" k="cost_usd" s={s} right />
            </tr>
          </thead>
          <tbody>
            {s.sorted.map((m) => (
              <tr key={m.model_id} className="border-t">
                <td className="py-2">
                  {m.display_name} <span className="text-caption text-text-muted">· {m.tier}</span>
                </td>
                <td className="py-2 pl-4 text-right">{num(m.calls)}</td>
                <td className="py-2 pl-4 text-right">{num(m.tokens)}</td>
                <td className="py-2 pl-4 text-right">{usd(m.cost_usd, 4)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function SessionsTable({ u }: { u: Usage }) {
  const s = useSorted(u.by_session, "cost_usd");
  const [wanted, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(s.sorted.length / PAGE));
  const page = Math.min(wanted, pages - 1); // a narrower filter can leave fewer pages
  const rows = s.sorted.slice(page * PAGE, page * PAGE + PAGE);
  return (
    <section aria-labelledby="by-session" className="space-y-2 rounded-xl border bg-surface p-4">
      <h2 id="by-session" className="text-body font-medium">
        By session
      </h2>
      <div className="relative overflow-x-auto">
        <table className="w-full min-w-[520px] text-small tabular-nums" data-testid="usage-sessions">
          <thead className="text-left text-text-muted">
            <tr>
              <SortHead label="Session" k="title" s={s} />
              <SortHead label="Cost" k="cost_usd" s={s} right />
              <SortHead label="Tasks passed" k="tasks_passed" s={s} right />
              <SortHead label="Escalations" k="escalations" s={s} right />
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.session_id} className="border-t">
                <td className="max-w-[320px] truncate py-2">
                  <Link href={`/s/${r.session_id}`} className="hover:underline">
                    {r.title || "New session"}
                  </Link>
                </td>
                <td className="py-2 pl-4 text-right">{usd(r.cost_usd, 4)}</td>
                <td className="py-2 pl-4 text-right">{r.tasks_passed}</td>
                <td className="py-2 pl-4 text-right">{r.escalations}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="flex items-center justify-end gap-2 text-small">
          <Button size="xs" variant="outline" disabled={page === 0} onClick={() => setPage(page - 1)}>
            Previous
          </Button>
          <span className="text-text-muted tabular-nums">
            Page {page + 1} of {pages}
          </span>
          <Button size="xs" variant="outline" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>
            Next
          </Button>
        </div>
      )}
    </section>
  );
}

/**
 * When the page last refreshed (ADR 0036). Shown when the period includes today; today's own figures are on the main
 * tiles (ADR 0039). Not `aria-live`: the time changes every 10 s, and that is not a status change.
 */
function LiveBadge({ updatedAt, fetching }: { updatedAt: number; fetching: boolean }) {
  const time = new Date(updatedAt).toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  return (
    <p
      className="inline-flex items-center gap-1.5 text-small text-text-muted min-[900px]:ml-auto"
      data-testid="usage-live"
      title={`Refreshes every ${LIVE_USAGE_MS / 1000} s while the period includes today`}
    >
      <span className={cn("size-2 rounded-full bg-success", fetching && "animate-pulse")} aria-hidden />
      <span className="font-medium text-text">Live</span>· updated <span className="tabular-nums">{time}</span>
    </p>
  );
}

/** The seven figures behind "More figures" (ADR 0039): useful when tuning the router, not needed to read the page. */
function MoreFigures({ k }: { k: Usage["kpis"] }) {
  const [open, setOpen] = useState(false);
  return (
    <Collapsible open={open} onOpenChange={setOpen}>
      <CollapsibleTrigger asChild>
        <Button variant="ghost" size="sm" className="-ml-2.5 text-text-muted hover:text-text">
          <ChevronDown className={cn("size-4 transition-transform", open && "rotate-180")} aria-hidden />
          <span>
            More figures<span className="hidden font-normal sm:inline">: cost per task, saving, escalations, caching</span>
          </span>
        </Button>
      </CollapsibleTrigger>
      <CollapsibleContent className="pt-2">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Kpi
            label="Cost per resolved task"
            value={k.cost_per_resolved_task_usd == null ? "-" : usd(k.cost_per_resolved_task_usd)}
            hint="Spend divided by the tasks that passed their checks. It includes chat, planning and review calls."
          />
          <Kpi
            label="Estimated saving"
            value={usd(k.est_saving_usd)}
            hint="An estimate: the same tokens priced at the reference frontier model, minus what was spent. Evaluation runs measure the real difference."
            sub={`vs ${usd(k.est_frontier_cost_usd)} frontier-only (estimate)`}
          />
          <Kpi
            label="Escalation rate"
            value={pct(k.escalation_rate)}
            hint="Share of tasks that were handed to a stronger model after failed checks, loops or errors."
            sub={`${k.escalated_tasks} tasks escalated`}
          />
          <Kpi
            label="Cache-hit rate"
            value={pct(k.cache_hit_rate)}
            hint="Share of prompt tokens read from the provider's prompt cache (cheaper)."
          />
          <Kpi
            label="Tokens per resolved task"
            value={k.tokens_per_resolved_task == null ? "-" : tokens(k.tokens_per_resolved_task)}
            hint="All tokens in this period (prompt, cached prompt, output and reasoning) divided by the tasks that passed. Failed attempts are included, so this is the fair number to compare with a frontier-only setup."
          />
          <Kpi
            label="Wasted on replaced attempts"
            value={pct(k.wasted_share)}
            hint="Tokens of runs that did not count: runs handed to another model or plan after they failed, and runs of tasks that failed. The estimated saving does not see this waste."
            sub={`${tokens(k.wasted_tokens)} tokens, ${usd(k.wasted_cost_usd)}`}
          />
          <Kpi
            label="Answers from cache"
            value={num(k.cached_responses ?? 0)}
            hint="Short one-off calls (request classification, titles, summaries) answered from the response cache: no tokens and no cost."
          />
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}

/**
 * Usage `/usage` (plan 7.4, made simpler by ADR 0039): filters, four main tiles with today's part, "More figures", a
 * per-day chart with a table twin, tables by model and session.
 */
export function UsagePage() {
  const [period, setPeriod] = useState<Period>("30");
  const [from, setFrom] = useState(daysAgo(29));
  const [to, setTo] = useState(daysAgo(0));
  const [projectId, setProjectId] = useState("all");
  const projects = useProjects();
  const range = period === "custom" ? { from, to } : { from: daysAgo(Number(period) - 1), to: daysAgo(0) };
  const live = range.to >= daysAgo(0); // only a period that includes today changes while you watch
  const usage = useUsage(
    {
      ...range,
      project_id: projectId === "all" ? undefined : projectId,
    },
    true,
    live,
  );
  const u = usage.data;
  const k = u?.kpis;
  const today = live ? u?.by_day.find((d) => d.day === daysAgo(0)) : undefined;
  const todayCalls = today?.calls ?? 0;
  const todayUsd = Number(today?.total_usd ?? 0);

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[1100px] space-y-6 px-4 py-6 min-[900px]:px-6">
        <h1 className="text-title font-semibold">Usage</h1>
        <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Filters">
          <Segmented
            label="Period"
            value={period}
            options={
              [
                ["7", "7 days"],
                ["30", "30 days"],
                ["custom", "Custom"],
              ] as const
            }
            onChange={setPeriod}
          />
          {period === "custom" && (
            <>
              <Input type="date" aria-label="From" value={from} max={to} onChange={(e) => setFrom(e.target.value)} className="h-8 w-auto" />
              <Input type="date" aria-label="To" value={to} min={from} onChange={(e) => setTo(e.target.value)} className="h-8 w-auto" />
            </>
          )}
          <Select value={projectId} onValueChange={setProjectId}>
            <SelectTrigger className="h-8 w-auto min-w-40" aria-label="Project">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All projects</SelectItem>
              {(projects.data?.items ?? []).map((p) => (
                <SelectItem key={p.id} value={p.id}>
                  {p.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <span className="text-caption text-text-muted">Days are UTC.</span>
          {u && live && <LiveBadge updatedAt={usage.dataUpdatedAt} fetching={usage.isFetching} />}
        </div>

        {usage.isPending ? (
          <ListSkeleton rows={5} />
        ) : usage.isError ? (
          <ErrorState message={errorMessage(usage.error)} onRetry={() => usage.refetch()} />
        ) : u && k ? (
          <>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <Kpi
                label="Model calls"
                value={num(k.calls)}
                hint="How many times the agent asked a model for an answer in this period."
                sub={live ? `${num(todayCalls)} today` : undefined}
              />
              <Kpi
                label="Tokens"
                value={tokens(k.tokens)}
                hint="Text sent to and received from the models: prompt, cached prompt, output and reasoning. The best measure of how much work was done."
                sub={live ? `${tokens(today?.tokens ?? 0)} today` : undefined}
              />
              <Kpi
                label="Spend"
                value={usd(k.spend_usd)}
                hint="What the model calls cost, at the prices in the model registry. Models on a free endpoint cost $0: they add calls and tokens, not spend."
                sub={live ? `${usd(todayUsd)} today${todayCalls > 0 && todayUsd === 0 ? " (free models)" : ""}` : undefined}
              />
              <Kpi
                label="Tasks passed"
                value={`${k.resolved_tasks} of ${k.tasks}`}
                hint="Tasks whose checks (build, lint, types, tests and review) passed in this period."
                sub={k.tasks ? `${pct(k.resolved_tasks / k.tasks)} passed` : undefined}
              />
            </div>
            <MoreFigures k={k} />
            {k.calls === 0 ? (
              <div className="rounded-xl border bg-surface">
                <EmptyState
                  icon={BarChart3}
                  title="No model calls in this period"
                  description="Spend, models and sessions appear here once the agent has run."
                />
              </div>
            ) : (
              <>
                <DayChart u={u} />
                {/* grid-cols-1 is minmax(0, 1fr): without it the column grows to the session table's min width and
                    the page scrolls sideways on phones; now each table scrolls in its own box. */}
                <div className="grid grid-cols-1 gap-6 min-[1600px]:grid-cols-2">
                  <ModelsTable u={u} />
                  <SessionsTable u={u} />
                </div>
              </>
            )}
          </>
        ) : null}
      </div>
    </div>
  );
}
