import { CheckCircle2, CircleDashed, Loader2, OctagonX, XCircle } from "lucide-react";

import { cn } from "@/lib/utils";

const STATUS: Record<string, { text: string; icon: typeof CheckCircle2; cls: string; spin?: boolean }> = {
  queued: { text: "Queued", icon: CircleDashed, cls: "text-text-muted" },
  running: { text: "Running", icon: Loader2, cls: "text-brand-text", spin: true },
  cancelling: { text: "Stopping", icon: Loader2, cls: "text-warning-text", spin: true },
  cancelled: { text: "Cancelled", icon: OctagonX, cls: "text-text-muted" },
  done: { text: "Done", icon: CheckCircle2, cls: "text-success-text" },
  failed: { text: "Failed", icon: XCircle, cls: "text-danger-text" },
};

/** Run status with an icon and a word (never colour alone). */
export function RunStatus({ status }: { status: string }) {
  const s = STATUS[status] ?? STATUS.queued;
  const Icon = s.icon;
  return (
    <span className={cn("inline-flex items-center gap-1.5 text-small", s.cls)} data-testid="eval-status" data-status={status}>
      <Icon className={cn("size-3.5", s.spin && "motion-safe:animate-spin")} aria-hidden />
      {s.text}
    </span>
  );
}
