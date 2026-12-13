/** Display helpers. Pure. */

export function usd(value: string | number | null | undefined, digits?: number): string {
  const n = typeof value === "number" ? value : Number(value ?? 0);
  if (!Number.isFinite(n)) return "$0.00";
  if (digits === undefined && n > 0 && n < 0.01) return "<$0.01";
  return `$${n.toFixed(digits ?? 2)}`;
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** "3 min ago", "yesterday", "just now". */
export function relativeTime(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  if (!Number.isFinite(t)) return "";
  const secs = Math.round((t - now) / 1000);
  if (Math.abs(secs) < 45) return "just now";
  const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto", style: "short" });
  for (const [unit, size] of UNITS) {
    if (Math.abs(secs) >= size || unit === "minute") return rtf.format(Math.round(secs / size), unit);
  }
  return "just now";
}

/** "250 ms", "1.5 s", "42 s", "2 min 0 s". Rounded before it is split, so 119.6 s is "2 min 0 s", not "1 min 60 s". */
export function duration(ms: number | null | undefined): string {
  if (ms == null) return "";
  if (ms < 1000) return `${ms} ms`;
  const tenths = Math.round(ms / 100);
  if (tenths < 100) return `${(tenths / 10).toFixed(1)} s`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  return `${Math.floor(s / 60)} min ${s % 60} s`;
}

/** A context window: "128k", "1M", "1.05M" (1,048,576 tokens). */
export function contextTokens(n: number): string {
  if (n >= 999_500) return `${Number((n / 1_000_000).toFixed(2))}M`;
  return `${Math.round(n / 1000)}k`;
}

export type StatusKind = "idle" | "running" | "waiting" | "done" | "failed" | "interrupted" | "stopped";

/** Session status -> label for the pill and the sidebar dot (plan 7.4). */
export function sessionStatus(status: string | null | undefined, hasRun = true): { kind: StatusKind; label: string } {
  switch (status) {
    case "running":
      return { kind: "running", label: "Working..." };
    case "waiting_approval":
      return { kind: "waiting", label: "Waiting for you" };
    case "failed":
      return { kind: "failed", label: "Failed" };
    case "interrupted":
      return { kind: "interrupted", label: "Interrupted" };
    case "stopped":
      return { kind: "stopped", label: "Stopped" };
    default:
      return hasRun ? { kind: "done", label: "Done" } : { kind: "idle", label: "Idle" };
  }
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}
