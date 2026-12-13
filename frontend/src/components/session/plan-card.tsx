"use client";

import { ArrowDown, ArrowUp, ClipboardList, Pencil, Trash2 } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api/client";
import { useApprovePlan, useRejectPlan, type EditedTask } from "@/lib/api/hooks";
import type { NoteItem, Payload } from "@/lib/transcript/reducer";
import { cn } from "@/lib/utils";

import { Markdown } from "./markdown";

interface PlanTaskData {
  id: string;
  title: string;
  description?: string;
  type?: string;
  files_hint?: string[];
  depends_on?: string[];
  acceptance?: { kind: string; value: string }[];
  risk_tags?: string[];
  hard?: boolean;
  est_files?: number;
}

const STATUS_TEXT: Record<string, string> = {
  approved: "Approved. The tasks run in order; follow them in the Tasks tab.",
  rejected: "Rejected.",
  superseded: "Replaced by a newer plan.",
};

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className="group rounded-lg border bg-background px-3 py-2">
      <summary className="cursor-pointer text-small font-medium select-none">{title}</summary>
      <div className="mt-2 text-small">{children}</div>
    </details>
  );
}

function toEdited(t: PlanTaskData): EditedTask {
  return {
    id: t.id,
    title: t.title,
    description: t.description ?? "",
    type: (t.type as EditedTask["type"]) ?? "feature",
    files_hint: t.files_hint ?? [],
    depends_on: t.depends_on ?? [],
    acceptance: (t.acceptance ?? []).map((a) => ({ kind: a.kind === "test" ? "test" : "command", value: a.value })),
    risk_tags: t.risk_tags ?? [],
    hard: t.hard ?? false,
    est_files: t.est_files ?? 1,
  };
}

type Acceptance = NonNullable<EditedTask["acceptance"]>;

const acceptanceText = (a: Acceptance | undefined) => (a ?? []).map((x) => x.value).join("\n");

/** The acceptance textarea -> checks, one per non-empty line; a line that was already a check keeps its kind. */
function parseAcceptance(text: string, before: Acceptance | undefined): Acceptance {
  return text
    .split("\n")
    .map((v) => v.trim())
    .filter(Boolean)
    .map((value) => ({ kind: (before ?? []).find((a) => a.value === value)?.kind ?? "command", value }));
}

/** Plan card (plan 7.5): summary, Spec / Plan / Decisions, tasks; Approve and build, Edit tasks, Reject. */
export function PlanCard({ note, sessionId }: { note: NoteItem; sessionId: string }) {
  const d = note.data;
  const tasks = ((d.tasks as PlanTaskData[]) ?? []).filter(Boolean);
  const adrs = (d.adrs as Payload[]) ?? [];
  const status = String(d.status ?? "draft");
  const draft = status === "draft";
  const approve = useApprovePlan(sessionId);
  const reject = useRejectPlan(sessionId);
  const [editing, setEditing] = useState(false);
  const [rows, setRows] = useState<EditedTask[]>([]);
  // The acceptance textareas as typed (by task id); parsed into checks only when the plan is approved.
  const [checks, setChecks] = useState<Record<string, string>>({});
  const [rejecting, setRejecting] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState<string | null>(null);

  const startEdit = () => {
    const edited = tasks.map(toEdited);
    setRows(edited);
    setChecks(Object.fromEntries(edited.map((t) => [t.id, acceptanceText(t.acceptance)])));
    setEditing(true);
  };
  const move = (i: number, by: number) =>
    setRows((r) => {
      const next = r.slice();
      const [t] = next.splice(i, 1);
      next.splice(i + by, 0, t);
      return next;
    });
  const update = (i: number, patch: Partial<EditedTask>) => setRows((r) => r.map((t, n) => (n === i ? { ...t, ...patch } : t)));

  const onApprove = async () => {
    setError(null);
    try {
      const edited = editing
        ? rows.map((t) => ({ ...t, acceptance: parseAcceptance(checks[t.id] ?? "", t.acceptance) }))
        : undefined;
      await approve.mutateAsync({ planId: note.id!, tasks: edited });
      setEditing(false);
    } catch (err) {
      setError(errorMessage(err));
    }
  };
  const onReject = async () => {
    setError(null);
    try {
      await reject.mutateAsync({ planId: note.id!, feedback });
      setRejecting(false);
    } catch (err) {
      setError(errorMessage(err));
    }
  };
  const busy = approve.isPending || reject.isPending;

  return (
    <section
      aria-label={`Plan: ${String(d.title ?? "")}`}
      className={cn("space-y-3 rounded-xl border p-4", draft ? "border-brand/40 bg-surface" : "bg-surface")}
      data-testid="plan-card"
      data-status={status}
    >
      <div className="flex items-start gap-2">
        <ClipboardList className="mt-0.5 size-4 shrink-0 text-brand-text" aria-hidden />
        <div className="min-w-0">
          <h3 className="text-body font-semibold">{String(d.title ?? "Plan")}</h3>
          {typeof d.summary === "string" && d.summary && <p className="text-small text-text-muted">{d.summary}</p>}
        </div>
      </div>

      <div className="space-y-2">
        {typeof d.spec_md === "string" && d.spec_md && (
          <Section title="Spec">
            <Markdown text={d.spec_md} />
          </Section>
        )}
        {typeof d.plan_md === "string" && d.plan_md && (
          <Section title="Plan">
            <Markdown text={d.plan_md} />
          </Section>
        )}
        {adrs.length > 0 && (
          <Section title={`Decisions (${adrs.length})`}>
            <ul className="space-y-2">
              {adrs.map((a, i) => (
                <li key={i}>
                  <p className="font-medium">{String(a.title ?? "")}</p>
                  <p>{String(a.decision ?? "")}</p>
                  {a.why ? <p className="text-text-muted">Why: {String(a.why)}</p> : null}
                </li>
              ))}
            </ul>
          </Section>
        )}
      </div>

      {editing ? (
        <ol className="space-y-2" aria-label="Edit tasks">
          {rows.map((t, i) => (
            <li key={t.id} className="space-y-1.5 rounded-lg border bg-background p-2">
              <div className="flex items-center gap-1">
                <span className="w-6 shrink-0 text-caption text-text-muted tabular-nums">{i + 1}</span>
                <Input
                  aria-label={`Task ${i + 1} title`}
                  value={t.title}
                  onChange={(e) => update(i, { title: e.target.value })}
                  className="h-8"
                />
                <Button size="icon" variant="ghost" aria-label={`Move task ${i + 1} up`} disabled={i === 0} onClick={() => move(i, -1)}>
                  <ArrowUp className="size-4" />
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={`Move task ${i + 1} down`}
                  disabled={i === rows.length - 1}
                  onClick={() => move(i, 1)}
                >
                  <ArrowDown className="size-4" />
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={`Remove task ${i + 1}`}
                  disabled={rows.length === 1}
                  onClick={() => setRows((r) => r.filter((_, n) => n !== i))}
                >
                  <Trash2 className="size-4" />
                </Button>
              </div>
              <Textarea
                aria-label={`Task ${i + 1} acceptance criteria, one command per line`}
                placeholder="Acceptance checks, one command per line"
                value={checks[t.id] ?? ""}
                onChange={(e) => setChecks((c) => ({ ...c, [t.id]: e.target.value }))}
                className="min-h-14 font-mono text-code"
              />
            </li>
          ))}
        </ol>
      ) : (
        <ol className="space-y-1.5" aria-label="Tasks">
          {tasks.map((t, i) => (
            <li key={t.id} className="flex items-start gap-2 text-small">
              <span className="w-6 shrink-0 text-text-muted tabular-nums">{i + 1}</span>
              <div className="min-w-0 flex-1">
                <span className="font-medium">{t.title}</span>
                {(t.risk_tags ?? []).map((tag) => (
                  <span key={tag} className="ml-1.5 rounded-full bg-warning-soft px-1.5 text-caption text-warning-text">
                    {tag}
                  </span>
                ))}
                {t.hard && <span className="ml-1.5 rounded-full bg-surface-3 px-1.5 text-caption">hard</span>}
                {(t.acceptance ?? []).length > 0 && (
                  <p className="truncate font-mono text-caption text-text-muted" title={(t.acceptance ?? []).map((a) => a.value).join("\n")}>
                    {(t.acceptance ?? []).map((a) => a.value).join(" · ")}
                  </p>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}

      {draft ? (
        rejecting ? (
          <div className="space-y-2">
            <label htmlFor={`reject-${note.id}`} className="text-small font-medium">
              What should change? (optional: with feedback, the agent makes a new plan)
            </label>
            <Textarea id={`reject-${note.id}`} value={feedback} onChange={(e) => setFeedback(e.target.value)} autoFocus />
            <div className="flex gap-2">
              <Button size="sm" variant="destructive" onClick={onReject} disabled={busy}>
                {feedback.trim() ? "Reject and replan" : "Reject plan"}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setRejecting(false)}>
                Cancel
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={onApprove} disabled={busy || (editing && rows.some((r) => !r.title.trim()))}>
              Approve and build
            </Button>
            {editing ? (
              <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                Discard edits
              </Button>
            ) : (
              <Button size="sm" variant="outline" onClick={startEdit}>
                <Pencil className="size-3.5" aria-hidden /> Edit tasks
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => setRejecting(true)}>
              Reject
            </Button>
          </div>
        )
      ) : (
        <p className="text-small text-text-muted">{STATUS_TEXT[status] ?? status}</p>
      )}
      {error && <p className="text-small text-danger-text">{error}</p>}
    </section>
  );
}
