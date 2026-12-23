"use client";

import { ArrowDown, FilePen } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Virtuoso, type VirtuosoHandle } from "react-virtuoso";

import { modelNames, toDisplay, type DisplayItem, type TranscriptState } from "@/lib/transcript/reducer";
import { cn } from "@/lib/utils";

import {
  ApprovalCard,
  AssistantMessage,
  CommandCard,
  EditCard,
  ErrorCard,
  ProjectNote,
  RoutingNote,
  StatusLine,
  SummaryCard,
  TodoList,
  ToolGroup,
  UserMessage,
  VerificationCard,
} from "./items";
import { PlanCard } from "./plan-card";

export interface TranscriptActions {
  sessionId?: string;
  onRetry?: () => void;
  onMerge?: () => void;
  onUndo?: () => void;
  /** Answer the agent's question asked before the work: sent as your next message (ADR 0053). */
  onAnswer?: (text: string) => Promise<void>;
}

const VIRTUALISE_AFTER = 200;

function Row({ d, state, actions }: { d: DisplayItem; state: TranscriptState; actions: TranscriptActions }): ReactNode {
  if (d.kind === "group") return <ToolGroup tools={d.tools} />;
  if (d.kind === "edit") return <EditCard tool={d.tool} />;
  if (d.kind === "command") return <CommandCard tool={d.tool} />;
  const item = d.item;
  switch (item.kind) {
    case "message": {
      if (item.role === "user") return <UserMessage item={item} />;
      const run = item.runId ? state.runs[item.runId] : undefined;
      const reason = run?.taskId ? (state.routing[run.taskId]?.reason as string | undefined) : undefined;
      return <AssistantMessage item={item} run={run} reason={reason} />;
    }
    case "routing":
    case "escalation":
      return <RoutingNote note={item} names={modelNames(state)} />;
    case "project":
      return <ProjectNote note={item} />;
    case "plan":
      return actions.sessionId ? <PlanCard note={item} sessionId={actions.sessionId} /> : null;
    case "verification":
      return <VerificationCard note={item} />;
    case "error":
      return <ErrorCard note={item} onRetry={actions.onRetry} />;
    case "summary":
      return <SummaryCard note={item} onMerge={actions.onMerge} onUndo={actions.onUndo} names={modelNames(state)} />;
    case "approval":
      return <ApprovalCard note={item} onAnswer={actions.onAnswer} />;
    case "todo":
      return <TodoList note={item} />;
    case "file":
      return (
        <p className="flex items-center gap-2 text-small text-text-muted">
          <FilePen className="size-3.5" aria-hidden />
          <span className="font-mono text-code">{item.path}</span>
          <span className="font-mono text-caption">
            +{item.additions} -{item.deletions}
          </span>
        </p>
      );
    default:
      return null;
  }
}

/** The conversation (plan 7.4/7.6): auto-scrolls only when the reader is at the bottom, else "Jump to latest". */
export function Transcript({
  state,
  running,
  actions,
  footer,
  className,
}: {
  state: TranscriptState;
  running: boolean;
  actions: TranscriptActions;
  footer?: ReactNode;
  className?: string;
}) {
  const display = useMemo(() => toDisplay(state.items), [state.items]);
  const scroller = useRef<HTMLDivElement>(null);
  const virtuoso = useRef<VirtuosoHandle>(null);
  const [atBottom, setAtBottom] = useState(true);
  const stick = useRef(true);
  const virtualise = display.length > VIRTUALISE_AFTER;

  const toBottom = useCallback(
    (smooth = false) => {
      if (virtualise) virtuoso.current?.scrollToIndex({ index: "LAST", align: "end", behavior: smooth ? "smooth" : "auto" });
      else scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: smooth ? "smooth" : "auto" });
    },
    [virtualise],
  );

  useLayoutEffect(() => {
    if (stick.current && !virtualise) toBottom();
  }, [state, toBottom, virtualise]);

  // Keep the bottom in view while content grows (images, highlighted code).
  useEffect(() => {
    const el = scroller.current;
    if (!el || virtualise) return;
    const ro = new ResizeObserver(() => {
      if (stick.current) el.scrollTop = el.scrollHeight;
    });
    if (el.firstElementChild) ro.observe(el.firstElementChild);
    return () => ro.disconnect();
  }, [virtualise]);

  const onScroll = () => {
    const el = scroller.current;
    if (!el) return;
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
    stick.current = bottom;
    setAtBottom(bottom);
  };

  const tail = (
    <>
      {running && state.activity && <StatusLine activity={state.activity} />}
      {footer}
    </>
  );

  return (
    <div className={cn("relative min-h-0 flex-1", className)}>
      {virtualise ? (
        <Virtuoso
          ref={virtuoso}
          className="h-full"
          data={display}
          followOutput={(bottom) => (bottom ? "auto" : false)}
          atBottomStateChange={(b) => {
            stick.current = b;
            setAtBottom(b);
          }}
          initialTopMostItemIndex={display.length - 1}
          computeItemKey={(_, d) => d.key}
          itemContent={(_, d) => (
            <div className="mx-auto w-full max-w-[var(--reading-width)] px-4 py-2 min-[900px]:px-6">
              <Row d={d} state={state} actions={actions} />
            </div>
          )}
          components={{
            Footer: () => <div className="mx-auto w-full max-w-[var(--reading-width)] space-y-4 px-4 pb-6 min-[900px]:px-6">{tail}</div>,
          }}
        />
      ) : (
        <div ref={scroller} onScroll={onScroll} className="h-full overflow-y-auto" data-testid="transcript">
          <div className="mx-auto flex w-full max-w-[var(--reading-width)] flex-col gap-4 px-4 pt-6 pb-6 min-[900px]:px-6">
            {display.map((d) => (
              <div key={d.key}>
                <Row d={d} state={state} actions={actions} />
              </div>
            ))}
            {tail}
          </div>
        </div>
      )}
      {!atBottom && (
        <button
          type="button"
          onClick={() => {
            stick.current = true;
            setAtBottom(true);
            toBottom(true);
          }}
          className="absolute bottom-3 left-1/2 inline-flex h-8 -translate-x-1/2 items-center gap-1.5 rounded-full border bg-surface px-3 text-small shadow-[var(--shadow-menu)] dark:shadow-none"
        >
          <ArrowDown className="size-3.5" aria-hidden /> Jump to latest
        </button>
      )}
    </div>
  );
}
