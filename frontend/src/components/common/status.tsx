import { AlertTriangle, CheckCircle2, CircleDashed, CircleSlash, Loader2, PauseCircle, XCircle } from "lucide-react";

import { sessionStatus, type StatusKind } from "@/lib/format";
import { cn } from "@/lib/utils";

const DOT: Record<StatusKind, string> = {
  idle: "bg-text-muted/50",
  running: "bg-info animate-pulse",
  waiting: "bg-warning",
  done: "bg-success",
  failed: "bg-danger",
  interrupted: "bg-warning",
  stopped: "bg-text-muted",
};

const PILL: Record<StatusKind, string> = {
  idle: "bg-surface-2 text-text-muted",
  running: "bg-info-soft text-info-text",
  waiting: "bg-warning-soft text-warning-text",
  done: "bg-success-soft text-success-text",
  failed: "bg-danger-soft text-danger-text",
  interrupted: "bg-warning-soft text-warning-text",
  stopped: "bg-surface-2 text-text-muted",
};

const ICON: Record<StatusKind, typeof Loader2> = {
  idle: CircleDashed,
  running: Loader2,
  waiting: PauseCircle,
  done: CheckCircle2,
  failed: XCircle,
  interrupted: AlertTriangle,
  stopped: CircleSlash,
};

/** Status dot for lists. The label is kept for screen readers (status is never colour alone). */
export function StatusDot({ status, hasRun = true, className }: { status: string; hasRun?: boolean; className?: string }) {
  const s = sessionStatus(status, hasRun);
  return (
    <span className={cn("inline-flex size-2 shrink-0 rounded-full", DOT[s.kind], className)} title={s.label}>
      <span className="sr-only">{s.label}</span>
    </span>
  );
}

/** Status pill: icon + text (plan 7.4 header). */
export function StatusPill({ status, hasRun = true }: { status: string; hasRun?: boolean }) {
  const s = sessionStatus(status, hasRun);
  const Icon = ICON[s.kind];
  return (
    <span
      className={cn("inline-flex h-6 items-center gap-1.5 rounded-full px-2.5 text-caption font-medium", PILL[s.kind])}
      data-testid="status-pill"
      data-status={s.kind}
    >
      <Icon className={cn("size-3.5", s.kind === "running" && "animate-spin")} aria-hidden />
      {s.label}
    </span>
  );
}
