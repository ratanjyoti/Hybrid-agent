"use client";

import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChevronRight,
  CircleSlash,
  FileCode2,
  FilePen,
  FileSearch,
  FolderPlus,
  FolderTree,
  GitCompare,
  ListTodo,
  Loader2,
  Search,
  ShieldAlert,
  TerminalSquare,
  XCircle,
} from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { errorMessage } from "@/lib/api/client";
import { useDecideApproval, useIsAdmin, type ApprovalChoice } from "@/lib/api/hooks";
import { duration, plural, usd } from "@/lib/format";
import { useUi } from "@/lib/store/ui";
import { groupLabel, type MessageItem, type NoteItem, type Payload, type RunItem, type ToolItem } from "@/lib/transcript/reducer";
import { cn } from "@/lib/utils";

import { CopyButton, Markdown } from "./markdown";
import { QuestionCard } from "./question-card";

const TIER_DOT: Record<string, string> = {
  frontier: "bg-tier-frontier",
  open: "bg-tier-open",
  small: "bg-tier-small",
  fake: "bg-tier-fake",
};

/** Model chip (plan 7.5): tier dot + model name; tooltip with the routing reason. */
export function ModelChip({ run, reason }: { run?: RunItem; reason?: string | null }) {
  if (!run) return null;
  const tier = run.tier || "open";
  const chip = (
    <span className="inline-flex h-6 max-w-full items-center gap-1.5 rounded-full border bg-surface px-2 text-caption text-text-muted" tabIndex={0}>
      <span className={cn("size-2 shrink-0 rounded-full", TIER_DOT[tier] ?? "bg-tier-small")} aria-hidden />
      <span className="truncate">
        {run.displayName || run.modelId} · {tier}
      </span>
    </span>
  );
  return (
    <Tooltip>
      <TooltipTrigger asChild>{chip}</TooltipTrigger>
      <TooltipContent className="max-w-xs">
        <p className="font-medium">{run.modelId}</p>
        <p>Role: {run.role.replace(/_/g, " ")}</p>
        {reason && <p>Why: {reason}</p>}
        {run.warning && <p>{run.warning}</p>}
      </TooltipContent>
    </Tooltip>
  );
}

export function UserMessage({ item }: { item: MessageItem }) {
  return (
    <div className="flex justify-end">
      <div
        className={cn(
          "max-w-[85%] rounded-xl bg-surface-2 px-4 py-3 text-reading break-words whitespace-pre-wrap",
          item.pending && "opacity-60",
        )}
        data-testid="user-message"
      >
        {item.text}
        {item.pending && <span className="sr-only"> (sending)</span>}
      </div>
    </div>
  );
}

export function AssistantMessage({ item, run, reason }: { item: MessageItem; run?: RunItem; reason?: string | null }) {
  return (
    <div className="space-y-2" data-testid="assistant-message">
      {run && (
        <div>
          <ModelChip run={run} reason={reason} />
        </div>
      )}
      <Markdown text={item.text} />
      {item.streaming && <span className="streaming-caret text-text-muted" aria-hidden />}
    </div>
  );
}

const TOOL_ICON: Record<string, typeof FileSearch> = {
  read_file: FileCode2,
  search: Search,
  list_dir: FolderTree,
  repo_map: FolderTree,
  git_diff: GitCompare,
  todo_write: ListTodo,
};
const TOOL_VERB: Record<string, string> = {
  read_file: "Read",
  search: "Searched",
  list_dir: "Listed",
  repo_map: "Mapped",
  git_diff: "Diffed",
  todo_write: "Updated the plan",
};

function StatusIcon({ status, exitCode }: { status: string; exitCode?: number | null }) {
  if (status === "running") return <Loader2 className="size-3.5 animate-spin text-text-muted" aria-label="Running" />;
  if (status === "ok" && (exitCode == null || exitCode === 0)) return <CheckCircle2 className="size-3.5 text-success-text" aria-label="Done" />;
  if (status === "cancelled" || status === "interrupted") return <CircleSlash className="size-3.5 text-text-muted" aria-label={status} />;
  return <XCircle className="size-3.5 text-danger-text" aria-label="Failed" />;
}

/**
 * Output or diff text in a box with a size limit. Once the text overflows, the box becomes a named region in the Tab
 * order, so keyboard users can scroll it (axe scrollable-region-focusable; Safari does not focus scroll boxes by
 * itself). Short text adds no Tab stop. `content` re-checks the overflow when the text changes (streamed output).
 */
export function ScrollBox({ label, content, className, children }: { label: string; content: string; className: string; children: ReactNode }) {
  const ref = useRef<HTMLPreElement>(null);
  const [scrolls, setScrolls] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    // The observer reports once when it starts (so new text is checked) and again when the box changes size.
    const ro = new ResizeObserver(() => setScrolls(el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1));
    ro.observe(el);
    return () => ro.disconnect();
  }, [content]);
  return (
    <pre
      ref={ref}
      tabIndex={scrolls ? 0 : undefined}
      role={scrolls ? "region" : undefined}
      aria-label={scrolls ? label : undefined}
      className={cn(className, "focus-visible:-outline-offset-2")}
    >
      {children}
    </pre>
  );
}

function Output({ text, truncated, label }: { text: string; truncated?: boolean; label: string }) {
  return (
    <div className="relative mt-1 rounded-lg border bg-surface-2">
      <CopyButton text={text} className="absolute top-1 right-1" />
      <ScrollBox label={label} content={text} className="max-h-80 overflow-auto p-3 pr-20 font-mono text-code whitespace-pre-wrap">
        {text || "(no output)"}
        {truncated && "\n... output truncated"}
      </ScrollBox>
    </div>
  );
}

function ToolRow({ t }: { t: ToolItem }) {
  const [open, setOpen] = useState(false);
  const Icon = TOOL_ICON[t.tool] ?? TerminalSquare;
  const hasOutput = Boolean(t.output);
  return (
    <li>
      <button
        type="button"
        onClick={() => hasOutput && setOpen((o) => !o)}
        aria-expanded={hasOutput ? open : undefined}
        disabled={!hasOutput}
        className="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-small enabled:hover:bg-surface-2 disabled:cursor-default max-[899px]:min-h-10"
      >
        <Icon className="size-3.5 shrink-0 text-text-muted" aria-hidden />
        <span className="shrink-0 text-text-muted">{TOOL_VERB[t.tool] ?? t.tool}</span>
        <span className="min-w-0 truncate font-mono text-code" title={t.argsSummary}>
          {t.argsSummary}
        </span>
        {t.summary && <span className="hidden shrink-0 truncate text-caption text-text-muted sm:inline">· {t.summary}</span>}
        <span className="ml-auto flex shrink-0 items-center gap-2 text-caption text-text-muted">
          {duration(t.durationMs)}
          <StatusIcon status={t.status} />
        </span>
      </button>
      {open && <Output text={t.output} truncated={t.truncated} label={`Output: ${TOOL_VERB[t.tool] ?? t.tool} ${t.argsSummary}`} />}
    </li>
  );
}

/** "Explored 6 files and 2 searches" (plan 7.5). */
export function ToolGroup({ tools }: { tools: ToolItem[] }) {
  const [open, setOpen] = useState(false);
  const running = tools.some((t) => t.status === "running");
  const failed = tools.some((t) => t.status !== "ok" && t.status !== "running");
  return (
    <div data-testid="tool-group">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex items-center gap-1.5 rounded-md py-1 pr-2 text-small text-text-muted transition-colors hover:text-text max-[899px]:min-h-10"
      >
        <ChevronRight className={cn("size-4 transition-transform", open && "rotate-90")} aria-hidden />
        {running ? <Loader2 className="size-3.5 animate-spin" aria-hidden /> : <FileSearch className="size-3.5" aria-hidden />}
        {groupLabel(tools)}
        {failed && <span className="text-danger-text">· some steps failed</span>}
      </button>
      {open && <ul className="mt-1 space-y-0.5 border-l pl-3">{tools.map((t) => <ToolRow key={t.key} t={t} />)}</ul>}
    </div>
  );
}

function DiffLines({ diff, path }: { diff: string; path: string }) {
  return (
    <ScrollBox label={`First lines of the diff of ${path}`} content={diff} className="overflow-x-auto border-t bg-surface-2 py-2 font-mono text-code">
      {diff.split("\n").map((line, i) => (
        <div
          key={i}
          className={cn(
            "px-3",
            line.startsWith("+") && "bg-success-soft text-success-text",
            line.startsWith("-") && "bg-danger-soft text-danger-text",
            line.startsWith("@@") && "text-info-text",
          )}
        >
          {line || " "}
        </div>
      ))}
    </ScrollBox>
  );
}

/** Edit card (plan 7.5): path, +a -d, the first 12 diff lines, "Open in Changes". */
export function EditCard({ tool }: { tool: ToolItem }) {
  const openTab = useUi((s) => s.openTab);
  const files = tool.files.length ? tool.files : null;
  if (!files) {
    return (
      <div className="flex items-center gap-2 text-small text-text-muted">
        <FilePen className="size-3.5" aria-hidden />
        <span>{tool.status === "running" ? "Editing" : "Edit"}</span>
        <span className="truncate font-mono text-code">{tool.argsSummary}</span>
        <StatusIcon status={tool.status} />
        {tool.status !== "ok" && tool.status !== "running" && tool.summary && <span className="text-danger-text">{tool.summary}</span>}
      </div>
    );
  }
  return (
    <div className="space-y-2">
      {files.map((f) => (
        <div key={f.key} className="overflow-hidden rounded-xl border bg-surface" data-testid="edit-card">
          <div className="flex items-center gap-2 px-3 py-2">
            <FilePen className="size-4 shrink-0 text-text-muted" aria-hidden />
            <span className="min-w-0 truncate font-mono text-code" title={f.path}>
              {f.path}
            </span>
            {f.change === "added" && <span className="rounded-full bg-success-soft px-1.5 text-caption text-success-text">new</span>}
            <span className="shrink-0 font-mono text-caption tabular-nums">
              <span className="text-success-text">+{f.additions}</span> <span className="text-danger-text">-{f.deletions}</span>
            </span>
            <Button variant="ghost" size="sm" className="ml-auto shrink-0" onClick={() => openTab("changes", f.path)}>
              Open in Changes <ArrowUpRight aria-hidden />
            </Button>
          </div>
          {f.diff && <DiffLines diff={f.diff} path={f.path} />}
        </div>
      ))}
    </div>
  );
}

/** Command card (plan 7.5): `$ command`, exit-code badge, the last 20 output lines, Expand, "Open in Terminal". */
export function CommandCard({ tool }: { tool: ToolItem }) {
  const openTab = useUi((s) => s.openTab);
  const [expanded, setExpanded] = useState(false);
  const lines = tool.output.replace(/\n$/, "").split("\n");
  const shown = expanded ? tool.output : lines.slice(-20).join("\n");
  const ok = tool.status === "ok" && (tool.exitCode == null || tool.exitCode === 0);
  const running = tool.status === "running";
  return (
    <div className="overflow-hidden rounded-xl border bg-surface" data-testid="command-card" data-status={running ? "running" : ok ? "success" : "error"}>
      <div className="flex items-center gap-2 px-3 py-2">
        <span className="font-mono text-code text-text-muted" aria-hidden>
          $
        </span>
        <span className="min-w-0 flex-1 truncate font-mono text-code" title={tool.argsSummary}>
          {tool.argsSummary}
        </span>
        {running ? (
          <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-info-soft px-2 py-0.5 text-caption text-info-text">
            <Loader2 className="size-3 animate-spin" aria-hidden /> Running
          </span>
        ) : ok ? (
          <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-success-soft px-2 py-0.5 text-caption text-success-text">
            <CheckCircle2 className="size-3" aria-hidden /> exit 0
          </span>
        ) : (
          <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-danger-soft px-2 py-0.5 text-caption text-danger-text">
            <XCircle className="size-3" aria-hidden /> {tool.exitCode != null ? `exit ${tool.exitCode}` : tool.status}
          </span>
        )}
        <span className="hidden shrink-0 text-caption text-text-muted sm:inline">{duration(tool.durationMs)}</span>
      </div>
      {tool.output && (
        <ScrollBox
          label={`Output of ${tool.argsSummary}`}
          content={shown}
          className="max-h-80 overflow-auto border-t bg-surface-2 px-3 py-2 font-mono text-code whitespace-pre-wrap"
        >
          {shown}
        </ScrollBox>
      )}
      <div className="flex items-center gap-1 border-t px-2 py-1">
        {lines.length > 20 && (
          <Button variant="ghost" size="sm" onClick={() => setExpanded((e) => !e)} aria-expanded={expanded}>
            {expanded ? "Collapse" : `Expand (${lines.length} lines)`}
          </Button>
        )}
        {tool.summary && <span className="truncate px-1 text-caption text-text-muted">{tool.summary}</span>}
        <Button variant="ghost" size="sm" className="ml-auto" onClick={() => openTab("terminal")}>
          Open in Terminal <ArrowUpRight aria-hidden />
        </Button>
      </div>
    </div>
  );
}

const TRIGGER_TEXT: Record<string, string> = {
  E2: "the checks failed again with the same error",
  E3: "the task conflicts with the plan",
  E4: "the run was going in circles",
  E5: "the run used up its budget",
  E6: "the context grew too large",
  E7: "the model could not be used (not reachable, or broken tool calls)",
  E8: "the review found blocking issues",
  E9: "no open model is reachable (rate limits or outages)",
};

/** The session started a new project of its own for the request (ADR 0038): a slim row with a link to it. */
export function ProjectNote({ note }: { note: NoteItem }) {
  const id = String(note.data.project_id ?? "");
  const name = String(note.data.project_name ?? "a new project");
  return (
    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-small text-text-muted" data-testid="project-note">
      <FolderPlus className="size-3.5 shrink-0 text-brand-text" aria-hidden />
      <span>
        Started a new project, <span className="font-medium text-text">{name}</span>, for this request.
      </span>
      {id && (
        <Link href={`/projects/${id}`} className="text-brand-text hover:underline">
          Project settings
        </Link>
      )}
    </div>
  );
}

/** Routing / escalation note (plan 7.5): a slim muted row with details on click. */
export function RoutingNote({ note, names }: { note: NoteItem; names?: Record<string, string> }) {
  const [open, setOpen] = useState(false);
  const d = note.data;
  const escalation = note.kind === "escalation";
  const name = (id: unknown) => (typeof id === "string" && id ? (names?.[id] ?? id) : "");
  const action = String(d.action ?? "escalate");
  const why = TRIGGER_TEXT[String(d.trigger)] ?? String(d.reason ?? "");
  let label: string;
  if (!escalation) {
    label = `Chose the ${String(d.role ?? "default").replace(/_/g, " ")} role${d.reason ? ` (${String(d.reason)})` : ""}`;
  } else if (action === "stop" || d.trigger === "STOP") {
    label =
      action === "rescue" ? `Retrying with ${name(d.to_model) || "the rescue model"}` : `Stopped this task: ${String(d.reason ?? "")}`;
  } else if (action === "replan") {
    label = `Replanning the task: ${why}`;
  } else if (action === "switch") {
    label = `Switched to ${name(d.to_model) || "another endpoint"}: ${why}`;
  } else if (action === "restart") {
    label = `Restarted with a short conversation on ${name(d.to_model) || "the same model"}: ${why}`;
  } else if (action === "advise") {
    label = `A stronger model wrote a fix plan; retrying on ${name(d.to_model) || "an open model"}: ${why}`;
  } else {
    label = `Escalated to ${name(d.to_model) || "a stronger model"}: ${why}`;
  }
  return (
    <div className="text-small text-text-muted" data-testid={escalation ? "escalation-note" : "routing-note"}>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex max-w-full items-center gap-1.5 text-left hover:text-text max-[899px]:min-h-10"
      >
        <ArrowUpRight className={cn("size-3.5 shrink-0", escalation && "text-warning-text")} aria-hidden />
        <span className="truncate">{label}</span>
      </button>
      {open && (
        <dl className="mt-1 ml-5 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-caption">
          {Object.entries(d)
            .filter(([k, v]) => v != null && typeof v !== "object" && k !== "task_id")
            .map(([k, v]) => (
              <div key={k} className="contents">
                <dt>{k.replace(/_/g, " ")}</dt>
                <dd className="font-mono break-all">{String(v)}</dd>
              </div>
            ))}
        </dl>
      )}
    </div>
  );
}

const STAGE_LABEL: Record<string, string> = {
  setup: "Setup",
  build: "Build",
  lint: "Lint",
  typecheck: "Types",
  test: "Tests",
  acceptance: "Acceptance",
  logic: "Logic check",
  review: "Review",
  none: "No checks",
};
const STAGE_ORDER = ["setup", "build", "lint", "typecheck", "test", "acceptance", "logic", "review", "none"];

/** Verification card (plan 7.5): stage chips in order; the failed stage opens with failing tests and output. */
export function VerificationCard({ note }: { note: NoteItem }) {
  const stages = ((note.data.stages as Payload[]) ?? [])
    .slice()
    .sort((a, b) => STAGE_ORDER.indexOf(String(a.stage)) - STAGE_ORDER.indexOf(String(b.stage)));
  const failed = stages.find((st) => st.status === "failed" || st.status === "error");
  const running = stages.some((st) => st.status === "running");
  const overall = failed ? "failed" : running ? "running" : "passed";
  return (
    <div className="space-y-2 rounded-xl border bg-surface px-4 py-3 text-small" data-testid="verification-card" data-status={overall}>
      <p className="flex items-center gap-2 font-medium">
        <ShieldAlert className="size-4 text-text-muted" aria-hidden />
        Checks{note.data.title ? `: ${String(note.data.title)}` : ""}
      </p>
      <ul className="flex flex-wrap gap-1.5" aria-label="Check stages">
        {stages.map((st) => {
          const status = String(st.status);
          const Icon = status === "running" ? Loader2 : status === "passed" ? CheckCircle2 : status === "skipped" ? CircleSlash : XCircle;
          return (
            <li
              key={String(st.stage)}
              className={cn(
                "inline-flex h-6 items-center gap-1 rounded-full border px-2 text-caption",
                status === "passed" && "text-success-text",
                (status === "failed" || status === "error") && "border-danger/40 bg-danger-soft text-danger-text",
                status === "running" && "text-info-text",
                status === "skipped" && "text-text-muted",
              )}
              title={typeof st.command === "string" ? st.command : undefined}
            >
              <Icon className={cn("size-3.5", status === "running" && "animate-spin")} aria-hidden />
              {STAGE_LABEL[String(st.stage)] ?? String(st.stage)}
              <span className="sr-only">: {status}</span>
              {status !== "running" && typeof st.duration_ms === "number" && st.duration_ms > 0 && (
                <span className="text-text-muted tabular-nums">{duration(st.duration_ms)}</span>
              )}
            </li>
          );
        })}
      </ul>
      {stages.some((st) => st.stage === "none") && (
        <p className="text-text-muted">No automatic checks are configured. Add .agent/agent.yaml to define them.</p>
      )}
      {failed && (
        <div className="space-y-1">
          {Array.isArray(failed.failing_tests) && failed.failing_tests.length > 0 && (
            <p>
              Failing: <span className="font-mono text-code">{(failed.failing_tests as string[]).slice(0, 8).join(", ")}</span>
            </p>
          )}
          {typeof failed.excerpt === "string" && failed.excerpt && (
            <pre className="max-h-48 overflow-auto rounded-lg bg-background p-2 font-mono text-code whitespace-pre-wrap">{failed.excerpt}</pre>
          )}
        </div>
      )}
    </div>
  );
}

const ERROR_HELP: Record<string, string> = {
  no_model_available: "Add a model key in .env, or use demo mode (LLM_MODE=fake).",
  models_busy: "Your message is kept. Retry it in a few minutes.",
  budget_reached: "Raise the budget named above in .env (then restart the stack), or start a new session.",
  sandbox_unavailable: "Check that Docker is running, then send the message again.",
  internal: "Send the message again. If it keeps failing, check the worker logs.",
  empty_answer: "Retry, or ask for a smaller part (for example the rules first, then the code).",
  project_limit: "Delete a project you no longer need, then try again.",
  project_too_large: "Delete the project, or start a new one with less data.",
  no_room: "Try again later.",
  all_busy: "Send the message again in a few minutes.",
  compute_limit: "Your earlier sessions stay readable.",
  sandbox_gone: "Earlier sessions stay readable. Import the project again to go on.",
};
/** For people who signed up (ADR 0047): they cannot change .env or see the server. */
const VISITOR_ERROR_HELP: Record<string, string> = {
  no_model_available: "This site has no working model right now. Try again later.",
  budget_reached: "The message above says which limit was reached.",
  sandbox_unavailable: "Send the message again in a moment.",
  internal: "Send the message again.",
};

/** Error card (plan 7.5): what failed, what to do, Retry/Resume, Details. */
export function ErrorCard({ note, onRetry }: { note: NoteItem; onRetry?: () => void }) {
  const code = String(note.data.code ?? "error");
  const message = String(note.data.message ?? "Something went wrong.");
  const isAdmin = useIsAdmin();
  const help = (!isAdmin && VISITOR_ERROR_HELP[code]) || ERROR_HELP[code] || "Try again, or rephrase the request.";
  return (
    <div role="alert" className="space-y-2 rounded-xl border border-danger/40 bg-danger-soft px-4 py-3 text-small" data-testid="error-card">
      <p className="flex items-start gap-2 font-medium text-danger-text">
        <XCircle className="mt-0.5 size-4 shrink-0" aria-hidden /> {message}
      </p>
      <p className="text-text">{help}</p>
      <div className="flex items-center gap-3">
        {note.data.retryable !== false && onRetry && (
          <Button size="sm" variant="outline" onClick={onRetry}>
            Retry
          </Button>
        )}
        <details className="text-caption text-text-muted">
          <summary className="cursor-pointer">Details</summary>
          <code className="font-mono">{code}</code>
        </details>
      </div>
    </div>
  );
}

/** Summary card (plan 7.5): files, tests, cost and model mix, actions. */
export function SummaryCard({
  note,
  onMerge,
  onUndo,
  names,
}: {
  note: NoteItem;
  onMerge?: () => void;
  onUndo?: () => void;
  names?: Record<string, string>;
}) {
  const openTab = useUi((s) => s.openTab);
  const d = note.data;
  const files = (d.changed_files as { path: string; status: string; additions: number; deletions: number }[]) ?? [];
  const mix = (d.model_mix as { model_id: string; display_name?: string; cost_usd: string; calls: number }[]) ?? [];
  const outcome = String(d.outcome ?? "");
  const planTasks = (d.plan_tasks as Record<string, number> | null) ?? null;
  const total = planTasks ? Object.values(planTasks).reduce((n, v) => n + v, 0) : 0;
  const passed = planTasks?.passed ?? 0;
  const ok = outcome === "finished" && (!planTasks || passed === total);
  const title = ok
    ? "Done"
    : outcome === "cancelled"
      ? "Stopped"
      : planTasks
        ? `${passed} of ${total} tasks passed`
        : "Finished with problems";
  const add = files.reduce((n, f) => n + (f.additions ?? 0), 0);
  const del = files.reduce((n, f) => n + (f.deletions ?? 0), 0);
  return (
    <div className="space-y-3 rounded-xl border bg-surface p-4" data-testid="summary-card">
      <div className="flex items-center gap-2">
        {ok ? <CheckCircle2 className="size-4 text-success-text" aria-hidden /> : <AlertTriangle className="size-4 text-warning-text" aria-hidden />}
        <span className="font-medium">{title}</span>
        <span className="ml-auto text-caption text-text-muted tabular-nums">{usd(d.cost_usd as string)}</span>
      </div>
      {typeof d.text === "string" && d.text && <p className="text-body">{d.text}</p>}
      <ul className="space-y-1 text-small">
        <li className="flex items-center gap-2 text-text-muted">
          <FilePen className="size-3.5" aria-hidden />
          {files.length ? (
            <>
              {plural(files.length, "file")} changed
              <span className="font-mono text-caption">
                <span className="text-success-text">+{add}</span> <span className="text-danger-text">-{del}</span>
              </span>
            </>
          ) : (
            "No files changed"
          )}
        </li>
        {typeof d.tests === "string" && d.tests && (
          <li className="flex items-center gap-2 text-text-muted">
            <CheckCircle2 className="size-3.5" aria-hidden /> Tests: {d.tests}
          </li>
        )}
        {mix.length > 0 && (
          <li className="text-caption text-text-muted">
            Models: {mix.map((m) => `${m.display_name ?? names?.[m.model_id] ?? m.model_id} (${plural(m.calls, "call")})`).join(", ")}
          </li>
        )}
      </ul>
      {files.length > 0 && (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => openTab("changes")}>
            Review changes
          </Button>
          {onMerge && (
            <Button size="sm" variant="outline" onClick={onMerge}>
              Merge into main
            </Button>
          )}
          {onUndo && (
            <Button size="sm" variant="ghost" onClick={onUndo}>
              Undo
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** Approval card (plan 7.5): Allow once / Allow for this session / Deny; keys a / s / d when focused. The agent's
 * questions (ADR 0053) get an answer box instead; `onAnswer` sends the answer to a question asked before the work. */
export function ApprovalCard({ note, onAnswer }: { note: NoteItem; onAnswer?: (text: string) => Promise<void> }) {
  if (note.data.kind === "task_failed") return <TaskFailedCard note={note} />;
  if (note.data.kind === "clarify" || note.data.kind === "question") return <QuestionCard note={note} onAnswer={onAnswer} />;
  return <CommandApproval note={note} />;
}

const DECIDED_TEXT: Record<string, string> = {
  retry: "Retrying with the rescue model.",
  skip: "Skipped this task.",
  stop: "Stopped.",
};

/** Stop (plan 5.4): what was tried, then Retry with the rescue model / Skip / Stop. */
function TaskFailedCard({ note }: { note: NoteItem }) {
  const decide = useDecideApproval();
  const [error, setError] = useState<string | null>(null);
  const d = note.data;
  const payload = (d.payload ?? {}) as Payload;
  const status = String(d.status ?? "pending");
  const pending = status === "pending";
  const options = (payload.options as string[]) ?? ["retry", "stop"];
  const tried = (payload.tried as string[]) ?? [];
  const rescue = payload.rescue_model ? String(payload.rescue_model) : null;
  const act = async (decision: ApprovalChoice) => {
    setError(null);
    try {
      await decide.mutateAsync({ id: note.id!, decision, scope: "once" });
    } catch (err) {
      setError(errorMessage(err));
    }
  };
  return (
    <div
      role="group"
      aria-label="A task needs your decision"
      className={cn("space-y-2 rounded-xl border px-4 py-3 text-small", pending ? "border-warning/50 bg-warning-soft" : "bg-surface text-text-muted")}
      data-testid="task-failed-card"
    >
      <p className="flex items-start gap-2 font-medium">
        <AlertTriangle className={cn("mt-0.5 size-4 shrink-0", pending && "text-warning-text")} aria-hidden />
        <span>
          {payload.status === "blocked" ? "The agent is blocked on" : "The agent could not finish"}: {String(payload.title ?? "this task")}
        </span>
      </p>
      {typeof payload.reason === "string" && payload.reason && <p>{payload.reason}</p>}
      {tried.length > 0 && <p className="text-text-muted">Tried: {tried.join(", then ")}.</p>}
      {pending ? (
        <div className="flex flex-wrap gap-2">
          {options.includes("retry") && (
            <Button size="sm" onClick={() => act("retry")} disabled={decide.isPending || !rescue}>
              {rescue ? `Retry with ${rescue}` : "No rescue model available"}
            </Button>
          )}
          {options.includes("skip") && (
            <Button size="sm" variant="outline" onClick={() => act("skip")} disabled={decide.isPending}>
              Skip this task
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => act("stop")} disabled={decide.isPending}>
            Stop
          </Button>
        </div>
      ) : (
        <p>{status === "expired" ? "Expired." : (DECIDED_TEXT[String(payload.decision)] ?? status)}</p>
      )}
      {error && <p className="text-danger-text">{error}</p>}
    </div>
  );
}

function CommandApproval({ note }: { note: NoteItem }) {
  const decide = useDecideApproval();
  const [error, setError] = useState<string | null>(null);
  const d = note.data;
  const payload = (d.payload ?? {}) as Payload;
  const status = String(d.status ?? "pending");
  const pending = status === "pending";
  const act = async (decision: "allow" | "deny", scope: "once" | "session") => {
    setError(null);
    try {
      await decide.mutateAsync({ id: note.id!, decision, scope });
    } catch (err) {
      setError(errorMessage(err));
    }
  };
  const onKey = (e: KeyboardEvent) => {
    if (!pending || e.target !== e.currentTarget) return;
    if (e.key === "a") void act("allow", "once");
    else if (e.key === "s") void act("allow", "session");
    else if (e.key === "d") void act("deny", "once");
  };
  const what = payload.command ? (
    <>
      The agent wants to run <code className="rounded bg-surface px-1 font-mono">{String(payload.command)}</code>
    </>
  ) : (
    <>The agent asks for permission ({String(d.kind ?? "action")})</>
  );
  return (
    <div
      tabIndex={pending ? 0 : -1}
      onKeyDown={onKey}
      aria-label={pending ? "Approval needed. Press a to allow once, s to allow for this session, d to deny." : undefined}
      className={cn("space-y-2 rounded-xl border px-4 py-3 text-small", pending ? "border-warning/50 bg-warning-soft" : "bg-surface text-text-muted")}
      data-testid="approval-card"
      data-approval-focus={pending ? "" : undefined}
    >
      <p className="flex items-start gap-2">
        <ShieldAlert className={cn("mt-0.5 size-4 shrink-0", pending && "text-warning-text")} aria-hidden />
        <span>{what}</span>
      </p>
      {typeof payload.reason === "string" && payload.reason && <p className="text-text-muted">Why it asks: {payload.reason}</p>}
      {pending ? (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => act("allow", "once")} disabled={decide.isPending}>
            Allow once <kbd className="ml-1 opacity-70">a</kbd>
          </Button>
          <Button size="sm" variant="outline" onClick={() => act("allow", "session")} disabled={decide.isPending}>
            Allow for this session <kbd className="ml-1 opacity-70">s</kbd>
          </Button>
          <Button size="sm" variant="ghost" onClick={() => act("deny", "once")} disabled={decide.isPending}>
            Deny <kbd className="ml-1 opacity-70">d</kbd>
          </Button>
        </div>
      ) : (
        <p>{status === "allowed" ? "Allowed." : status === "denied" ? "Denied." : status === "expired" ? "Expired (the agent stopped)." : status}</p>
      )}
      {error && <p className="text-danger-text">{error}</p>}
    </div>
  );
}

/** Todo checklist from todo_write (plan 7.5): at most 7 lines, then "Show all". */
export function TodoList({ note }: { note: NoteItem }) {
  const [all, setAll] = useState(false);
  const items = (note.data.items as { id: string; text: string; status: string }[]) ?? [];
  if (!items.length) return null;
  const shown = all ? items : items.slice(0, 7);
  return (
    <div className="rounded-xl border bg-surface px-4 py-3 text-small">
      <ul className="space-y-1">
        {shown.map((t) => (
          <li key={t.id} className="flex items-center gap-2">
            {t.status === "completed" ? (
              <CheckCircle2 className="size-3.5 text-success-text" aria-hidden />
            ) : t.status === "in_progress" ? (
              <Loader2 className="size-3.5 animate-spin text-info-text" aria-hidden />
            ) : (
              <span className="size-3.5 rounded-full border" aria-hidden />
            )}
            <span className={cn(t.status === "completed" && "text-text-muted line-through")}>{t.text}</span>
            <span className="sr-only">({t.status.replace("_", " ")})</span>
          </li>
        ))}
      </ul>
      {items.length > 7 && (
        <button type="button" onClick={() => setAll((a) => !a)} className="mt-1 text-caption text-brand-text hover:underline max-[899px]:min-h-10">
          {all ? "Show less" : `Show all (${items.length})`}
        </button>
      )}
    </div>
  );
}

/** Status line (plan 7.5): animated dots + current step. aria-live announces the step, not the tokens. */
export function StatusLine({ activity }: { activity: string }) {
  return (
    <div className="flex items-center gap-2 text-small text-text-muted" data-testid="status-line">
      <span className="flex gap-1" aria-hidden>
        {[0, 1, 2].map((i) => (
          <span key={i} className="size-1.5 animate-bounce rounded-full bg-brand" style={{ animationDelay: `${i * 120}ms` }} />
        ))}
      </span>
      <span aria-live="polite">{activity}...</span>
    </div>
  );
}

export function Banner({ tone, icon, children }: { tone: "warning" | "info" | "danger"; icon?: ReactNode; children: ReactNode }) {
  const cls = {
    warning: "border-warning/40 bg-warning-soft text-warning-text",
    info: "border-info/30 bg-info-soft text-info-text",
    danger: "border-danger/40 bg-danger-soft text-danger-text",
  }[tone];
  return (
    <div role="status" className={cn("flex flex-wrap items-center gap-2 rounded-xl border px-4 py-2.5 text-small", cls)}>
      {icon}
      {children}
    </div>
  );
}
