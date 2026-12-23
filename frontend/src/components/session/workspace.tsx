"use client";

import { AlertTriangle, Loader2, RotateCcw, WifiOff } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { Group, Panel, Separator } from "react-resizable-panels";
import { toast } from "sonner";

import { ErrorState } from "@/components/common/empty-state";
import { TranscriptSkeleton } from "@/components/common/skeletons";
import { RUN_TESTS_EVENT } from "@/components/shell/command-palette";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { ApiError, errorMessage, idempotencyKey } from "@/lib/api/client";
import {
  useChanges,
  useProject,
  useResumeSession,
  useSendMessage,
  useSession,
  useStopSession,
  type Mode,
  type Policy,
} from "@/lib/api/hooks";
import { useSessionEvents } from "@/lib/sse/use-session-events";
import { PANEL_TABS, useUi } from "@/lib/store/ui";
import { isBusy } from "@/lib/transcript/busy";
import { useMedia } from "@/lib/use-dark";

import { isTyping } from "../shell/app-shell";
import { CHAT } from "../home/home";
import { useWorkspaceActions, WorkspaceActionsProvider } from "./actions";
import { Composer, type ComposerHandle, type ComposerSubmit } from "./composer";
import { SessionHeader } from "./header";
import { BudgetDialog } from "./budget-dialog";
import { Banner } from "./items";
import { ProgressStrip } from "./progress-strip";
import { RightPanel } from "./right-panel";
import { Transcript } from "./transcript";

/** After a 409 session_busy, wait this long before the queued message is tried again (no tight POST loop). */
const BUSY_RETRY_MS = 2000;

type Live = ReturnType<typeof useSessionEvents>;
/** A follow-up waiting for the agent; it is not sent before `notBefore` (ms since epoch). */
type Queued = { v: ComposerSubmit; notBefore: number };

function Conversation({ sessionId, live }: { sessionId: string; live: Live }) {
  const router = useRouter();
  const session = useSession(sessionId);
  const send = useSendMessage(sessionId);
  const stop = useStopSession(sessionId);
  const resume = useResumeSession(sessionId);
  const actions = useWorkspaceActions();
  const composer = useRef<ComposerHandle>(null);
  // Lookups stay inside this conversation: a hidden earlier session page can stay mounted (cacheComponents).
  const root = useRef<HTMLDivElement>(null);
  const [queued, setQueued] = useState<Queued | null>(null);
  const [mode, setMode] = useState<Mode | null>(null);
  const [policy, setPolicy] = useState<Policy | null>(null);

  const s = session.data;
  const project = useProject(s?.project_id ?? "");
  const isChat = project.data?.kind === "chat"; // no project yet (ADR 0038)
  const status = live.state.status ?? s?.status ?? "idle";
  // A question asked before the work (ADR 0053) waits for your next message: the composer stays free.
  const running = isBusy(status, live.state.items);
  const hasRun = live.state.items.length > 0 || (s?.last_seq ?? 0) > 0;

  const post = useCallback(
    async (v: ComposerSubmit) => {
      live.addPending(v.text, v.mode);
      try {
        await send.mutateAsync({ ...v, key: idempotencyKey() });
      } catch (err) {
        live.dropPending();
        if (err instanceof ApiError && err.code === "session_busy") {
          // The server is ahead of the live status (a turn is queued): retry later, or when the run ends.
          setQueued({ v, notBefore: Date.now() + BUSY_RETRY_MS });
          return;
        }
        toast.error(errorMessage(err));
        throw err;
      }
    },
    [live, send],
  );

  // A queued follow-up goes out when the agent finishes (plan 7.7), but never before its `notBefore`.
  useEffect(() => {
    if (!queued || running || live.connection !== "open") return;
    const t = setTimeout(
      () => {
        setQueued(null);
        void post(queued.v).catch(() => undefined);
      },
      Math.max(0, queued.notBefore - Date.now()),
    );
    return () => clearTimeout(t);
  }, [queued, running, live.connection, post]);

  // Waiting for approval: move focus to the approval card (plan 7.7).
  useEffect(() => {
    if (status === "waiting_approval") {
      const t = setTimeout(() => root.current?.querySelector<HTMLElement>("[data-approval-focus]")?.focus(), 50);
      return () => clearTimeout(t);
    }
  }, [status, live.state.items.length]);

  const doStop = useCallback(() => {
    setQueued(null);
    stop.mutate(undefined, {
      onError: (err) => toast.error(errorMessage(err)),
    });
  }, [stop]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      const ui = useUi.getState();
      if (mod && e.key.toLowerCase() === "j") {
        e.preventDefault();
        ui.togglePanel();
      } else if (mod && /^[1-4]$/.test(e.key)) {
        e.preventDefault();
        ui.openTab(PANEL_TABS[Number(e.key) - 1]);
      } else if (e.key === "Escape" && running && !e.defaultPrevented) {
        const el = e.target as HTMLElement | null;
        const inOverlay = el?.closest("[role=dialog],[role=menu],[role=listbox],[data-radix-popper-content-wrapper]");
        if (!inOverlay && (!isTyping(e.target) || el?.hasAttribute("data-composer"))) {
          e.preventDefault();
          doStop();
        }
      }
    };
    const onRunTests = () =>
      void post({
        text: "/test",
        mode: "build",
        policy: policy ?? (s?.policy as Policy) ?? "auto",
        mentions: [],
      }).catch(() => undefined);
    window.addEventListener("keydown", onKey);
    window.addEventListener(RUN_TESTS_EVENT, onRunTests);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener(RUN_TESTS_EVENT, onRunTests);
    };
  }, [running, doStop, post, policy, s?.policy]);

  const onClientCommand = (cmd: string) => {
    if (cmd === "/cost") root.current?.querySelector<HTMLButtonElement>("[data-testid=cost-chip]")?.click();
    else if (cmd === "/undo") actions.undo();
    else if (cmd === "/clear" && s) {
      useUi.getState().setHomeProject(isChat ? CHAT : s.project_id);
      router.push("/");
    }
  };

  const reasonText = live.state.statusReason ?? s?.status_reason;
  const lastUser = useMemo(
    () => [...live.state.items].reverse().find((i) => i.kind === "message" && i.role === "user"),
    [live.state.items],
  );

  if (session.isError) {
    const notFound = session.error instanceof ApiError && session.error.status === 404;
    return (
      <div className="mx-auto w-full max-w-xl p-6">
        <ErrorState
          message={notFound ? "This session does not exist or was deleted." : errorMessage(session.error)}
          onRetry={notFound ? undefined : () => session.refetch()}
        />
      </div>
    );
  }

  return (
    <div ref={root} className="flex h-full min-h-0 flex-col">
      {s ? (
        <SessionHeader session={{ ...s, status }} items={live.state.items} hasRun={hasRun} />
      ) : (
        <div className="h-[52px] shrink-0 border-b" />
      )}
      <div className="flex min-h-0 flex-1 flex-col">
        {(live.connection === "reconnecting" || live.connection === "lost") && (
          <div className="mx-auto w-full max-w-[var(--reading-width)] px-4 pt-3 min-[900px]:px-6">
            {live.connection === "reconnecting" ? (
              <Banner tone="info" icon={<Loader2 className="size-4 animate-spin" aria-hidden />}>
                Reconnecting...
              </Banner>
            ) : (
              <Banner tone="danger" icon={<WifiOff className="size-4" aria-hidden />}>
                Connection lost.
                <Button size="xs" variant="outline" onClick={live.retry}>
                  Retry
                </Button>
              </Banner>
            )}
          </div>
        )}
        {!live.loaded && !session.isError ? (
          <div className="mx-auto w-full max-w-[var(--reading-width)] flex-1 px-4 pt-6 min-[900px]:px-6">
            <TranscriptSkeleton />
          </div>
        ) : (
          <Transcript
            state={live.state}
            running={running}
            actions={{
              onRetry:
                lastUser && lastUser.kind === "message"
                  ? () =>
                      void post({
                        text: lastUser.text,
                        mode: (mode ?? s?.mode ?? "build") as Mode,
                        policy: (policy ?? s?.policy ?? "auto") as Policy,
                        mentions: [],
                      }).catch(() => undefined)
                  : undefined,
              onMerge: actions.merge,
              onUndo: actions.undo,
              onAnswer: async (text) => {
                // Only a build or plan message answers the question (ADR 0053): ask mode would leave it open.
                const current = (mode ?? s?.mode ?? "build") as Mode;
                await post({
                  text,
                  mode: current === "ask" ? "build" : current,
                  policy: (policy ?? s?.policy ?? "auto") as Policy,
                  mentions: [],
                });
              },
              sessionId,
            }}
            footer={
              status === "interrupted" ? (
                <Banner tone="warning" icon={<AlertTriangle className="size-4" aria-hidden />}>
                  The agent was interrupted
                  {reasonText ? ` (${reasonText})` : " (server restart)"}.
                  <Button
                    size="xs"
                    variant="outline"
                    onClick={() =>
                      resume.mutate(undefined, {
                        onError: (err) => toast.error(errorMessage(err)),
                      })
                    }
                    disabled={resume.isPending}
                  >
                    <RotateCcw aria-hidden /> Resume
                  </Button>
                </Banner>
              ) : null
            }
          />
        )}
        <div className="mx-auto w-full max-w-[var(--reading-width)] shrink-0 px-3 pb-3 min-[900px]:px-6 min-[900px]:pb-4">
          <ProgressStrip state={live.state} />
          <BudgetDialog state={live.state} since={live.replayEnd} />
          <Composer
            ref={composer}
            sessionId={sessionId}
            autoFocus
            placeholder={isChat ? "Ask a follow-up, or describe what to build..." : undefined}
            mode={(mode ?? s?.mode ?? "build") as Mode}
            policy={(policy ?? s?.policy ?? "auto") as Policy}
            onModeChange={setMode}
            onPolicyChange={setPolicy}
            running={running}
            onStop={doStop}
            disabled={!s}
            onSubmit={async (v) => {
              if (running) {
                setQueued({ v, notBefore: 0 });
                return;
              }
              await post(v);
            }}
            onClientCommand={onClientCommand}
            hint={
              queued ? (
                <span>
                  Will be sent when the agent finishes.{" "}
                  <button type="button" className="underline" onClick={() => setQueued(null)}>
                    Cancel
                  </button>
                </span>
              ) : undefined
            }
          />
        </div>
      </div>
    </div>
  );
}

/** Session workspace `/s/[id]` (plan 7.4): conversation + resizable right panel. */
export function SessionWorkspace({ sessionId }: { sessionId: string }) {
  const session = useSession(sessionId);
  const panelOpen = useUi((s) => s.panelOpen);
  const setPanelOpen = useUi((s) => s.setPanelOpen);
  const panelSize = useUi((s) => s.panelSize);
  const setPanelSize = useUi((s) => s.setPanelSize);
  const wide = useMedia("(min-width: 1280px)");
  const narrow = !useMedia("(min-width: 900px)");
  const changes = useChanges(sessionId, panelOpen);
  const live = useSessionEvents(sessionId);
  const status = live.state.status ?? session.data?.status ?? "idle";

  const panel = <RightPanel sessionId={sessionId} items={live.state.items} changeCount={changes.data?.files.length ?? 0} />;
  const readingWidth = {
    "--reading-width": panelOpen && wide ? "100%" : "820px",
  } as CSSProperties;
  // Below 1280px the group holds only the conversation; the library's touch-action (pan-y) would block pinch-zoom.
  const fill = wide ? "h-full" : "h-full !touch-auto";

  return (
    <WorkspaceActionsProvider sessionId={sessionId} running={isBusy(status, live.state.items)} branch={session.data?.branch ?? "the session branch"}>
      <div className="flex h-full min-h-0" style={readingWidth}>
        {/* One tree at every width: crossing 1280px must not remount the conversation (queued follow-up, draft). */}
        <Group
          orientation="horizontal"
          className={fill}
          onLayoutChanged={(layout) => {
            const v = layout["panel"];
            if (panelOpen && typeof v === "number") setPanelSize(v);
          }}
        >
          <Panel id="conversation" minSize="30" className={fill}>
            <Conversation sessionId={sessionId} live={live} />
          </Panel>
          {wide && panelOpen && (
            <>
              <Separator className="w-px bg-border transition-colors outline-none hover:bg-brand focus-visible:w-1 focus-visible:bg-brand data-[separator=active]:bg-brand" />
              <Panel id="panel" defaultSize={String(panelSize)} minSize={380} maxSize="70" className="h-full border-l">
                {panel}
              </Panel>
            </>
          )}
        </Group>
        {!wide && (
          <Sheet open={panelOpen} onOpenChange={setPanelOpen}>
            <SheetContent
              side="right"
              showCloseButton={false}
              className={
                narrow
                  ? "p-0 data-[side=right]:w-screen data-[side=right]:max-w-none data-[side=right]:sm:max-w-none"
                  : "p-0 data-[side=right]:w-[min(560px,90vw)] data-[side=right]:max-w-none data-[side=right]:sm:max-w-none"
              }
            >
              <SheetTitle className="sr-only">Workspace panel</SheetTitle>
              {panel}
            </SheetContent>
          </Sheet>
        )}
      </div>
    </WorkspaceActionsProvider>
  );
}
