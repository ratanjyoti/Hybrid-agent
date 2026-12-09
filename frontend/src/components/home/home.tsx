"use client";

import {
  FileArchive,
  FolderGit2,
  GitBranch,
  Info,
  MessageSquare,
  Plus,
  Sparkles,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { EmptyState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { StatusDot } from "@/components/common/status";
import {
  NewProjectDialog,
  type Source,
} from "@/components/projects/new-project-dialog";
import { Composer, type ComposerHandle } from "@/components/session/composer";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { errorMessage } from "@/lib/api/client";
import {
  useChatProject,
  useCreateSession,
  useMe,
  useProjects,
  useRecentSessions,
} from "@/lib/api/hooks";
import { relativeTime, sessionStatus, usd } from "@/lib/format";
import { useUi } from "@/lib/store/ui";

const STARTERS = [
  "Build a Next.js todo app",
  "Add tests to this project",
  "Explain this codebase",
  "Fix failing tests",
];
const CHAT_STARTERS = [
  "Explain how HTTPS works",
  "Write a polite follow-up email",
  "Compare Python and Go",
  "Plan a 3-day trip to Rome",
];
const NEW_PROJECT = "__new__";
/** General chat: no project; the agent answers questions on any topic and does not edit code. */
/** Picker value for General chat (no project). */
export const CHAT = "__chat__";

export function Home() {
  const router = useRouter();
  const me = useMe();
  const projects = useProjects();
  const recent = useRecentSessions(8);
  const create = useCreateSession();
  const chatProject = useChatProject();
  const { mode, policy, setMode, setPolicy, lastProjectId, setLastProject } =
    useUi();
  const [dialog, setDialog] = useState<{ open: boolean; source: Source }>({
    open: false,
    source: "empty",
  });
  const [error, setError] = useState<string | null>(null);
  const composer = useRef<ComposerHandle>(null);

  const list = projects.data?.items ?? [];
  const ready = list.filter((p) => p.status === "ready");
  const chat =
    lastProjectId === CHAT ||
    (projects.isSuccess &&
      ready.length === 0 &&
      !list.some((p) => p.id === lastProjectId));
  const projectId = chat
    ? ""
    : (ready.find((p) => p.id === lastProjectId)?.id ?? ready[0]?.id ?? "");
  const importing = chat
    ? undefined
    : list.find((p) => p.id === lastProjectId && p.status !== "ready");

  useEffect(() => {
    if (!chat && projectId && projectId !== lastProjectId && !importing)
      setLastProject(projectId);
  }, [chat, projectId, lastProjectId, importing, setLastProject]);

  const openDialog = (source: Source) => setDialog({ open: true, source });

  const banner = me.data && !me.data.has_provider_key && (
    <div
      role="note"
      className="flex items-start gap-3 rounded-xl border border-info/30 bg-info-soft px-4 py-3 text-small text-info-text"
    >
      <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
      <p>
        {me.data.llm_mode === "fake" ? (
          <>
            <strong className="font-semibold">Demo mode.</strong> Replies come
            from scripts, not real models, and cost nothing. Add a model key to{" "}
            <code className="font-mono">.env</code> and set{" "}
            <code className="font-mono">LLM_MODE=live</code> to use real
            models.{" "}
          </>
        ) : (
          <>
            Add a model key to <code className="font-mono">.env</code> to start.
            Demo mode works without keys.{" "}
          </>
        )}
        <Link href="/settings#providers" className="font-medium underline">
          How to
        </Link>
      </p>
    </div>
  );

  const projectPicker = (
    <Select
      value={chat ? CHAT : importing ? importing.id : projectId}
      onValueChange={(v) =>
        v === NEW_PROJECT ? openDialog("empty") : setLastProject(v)
      }
    >
      <SelectTrigger
        className="h-8 w-auto max-w-[220px] gap-1.5 border-none bg-surface-2 text-small shadow-none"
        aria-label="Project"
      >
        {!chat && <FolderGit2 className="size-4 text-text-muted" aria-hidden />}
        <SelectValue placeholder="Choose a project" />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={CHAT}>
          <MessageSquare className="size-4" aria-hidden /> General chat (no
          project)
        </SelectItem>
        <SelectSeparator />
        {list.map((p) => (
          <SelectItem key={p.id} value={p.id} disabled={p.status !== "ready"}>
            {p.name}
            {p.status !== "ready" && (
              <span className="text-text-muted">
                {" "}
                · {p.status === "failed" ? "import failed" : "importing..."}
              </span>
            )}
          </SelectItem>
        ))}
        {list.length > 0 && <SelectSeparator />}
        <SelectItem value={NEW_PROJECT}>
          <Plus className="size-4" aria-hidden /> New project...
        </SelectItem>
      </SelectContent>
    </Select>
  );

  const noProjects = projects.isSuccess && list.length === 0;

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[760px] flex-col gap-8 px-4 py-10 min-[900px]:px-6 min-[900px]:py-16">
        <h1 className="text-center text-greeting font-semibold">
          What do you want to build or ask?
        </h1>
        {banner}
        <div className="space-y-3">
          <Composer
            ref={composer}
            autoFocus
            hideMode={chat}
            placeholder={chat ? "Ask anything..." : undefined}
            mode={mode}
            policy={policy}
            onModeChange={setMode}
            onPolicyChange={setPolicy}
            disabled={
              (!chat && !projectId) || create.isPending || chatProject.isPending
            }
            left={projectPicker}
            hint={
              chatProject.isPending
                ? "Preparing General chat (first time only)..."
                : chat
                  ? "General chat: ask anything. Pick a project to have the agent change code."
                  : importing
                    ? `${importing.name} is ${importing.status === "failed" ? "not imported: " + (importing.error ?? "the import failed") : "being imported..."}`
                    : undefined
            }
            onClientCommand={(cmd) =>
              setError(`${cmd} works inside a session.`)
            }
            onSubmit={async (v) => {
              setError(null);
              try {
                const target = chat
                  ? (await chatProject.mutateAsync()).id
                  : projectId;
                const res = await create.mutateAsync({
                  projectId: target,
                  ...v,
                  ...(chat ? { mode: "ask" as const } : {}),
                });
                router.push(`/s/${res.session.id}`);
              } catch (err) {
                setError(errorMessage(err));
                throw err;
              }
            }}
          />
          {error && (
            <p
              role="alert"
              className="rounded-lg bg-danger-soft px-3 py-2 text-small text-danger-text"
            >
              {error}
            </p>
          )}
          <div
            className="flex flex-wrap justify-center gap-2"
            aria-label="Starters"
          >
            {(chat ? CHAT_STARTERS : STARTERS).map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => composer.current?.setText(s)}
                className="h-8 rounded-full border bg-surface px-3 text-small text-text-muted transition-colors hover:border-border-strong hover:text-text"
              >
                {s}
              </button>
            ))}
          </div>
        </div>
        {noProjects && (
          <div className="rounded-2xl border bg-surface">
            <EmptyState
              icon={FolderGit2}
              title="Create your first project"
              description="To have the agent write and change code, give it a project: a Git repository, a zip of your code, or a fresh template."
              action={
                <div className="flex flex-wrap justify-center gap-2">
                  <Button variant="outline" onClick={() => openDialog("git")}>
                    <GitBranch className="size-4" aria-hidden /> Git URL
                  </Button>
                  <Button variant="outline" onClick={() => openDialog("zip")}>
                    <FileArchive className="size-4" aria-hidden /> Upload zip
                  </Button>
                  <Button onClick={() => openDialog("empty")}>
                    <Sparkles className="size-4" aria-hidden /> Start from a
                    template
                  </Button>
                </div>
              }
            />
          </div>
        )}

        <section aria-labelledby="recent-heading" className="space-y-2">
          <div className="flex items-center justify-between">
            <h2
              id="recent-heading"
              className="text-small font-medium text-text-muted"
            >
              Recent sessions
            </h2>
            <button
              type="button"
              onClick={() => useUi.getState().setPalette(true)}
              className="text-small text-brand-text hover:underline"
            >
              See all
            </button>
          </div>
          {recent.isPending ? (
            <ListSkeleton rows={4} />
          ) : recent.data?.items.length ? (
            <ul className="divide-y overflow-hidden rounded-xl border bg-surface">
              {recent.data.items.map((s) => (
                <li key={s.id}>
                  <Link
                    href={`/s/${s.id}`}
                    className="flex items-center gap-3 px-4 py-2.5 transition-colors hover:bg-surface-2"
                  >
                    <StatusDot status={s.status} hasRun={s.last_seq > 0} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-body">
                        {s.title || "New session"}
                      </span>
                      <span className="block truncate text-caption text-text-muted">
                        {s.project_name} ·{" "}
                        {sessionStatus(s.status, s.last_seq > 0).label}
                      </span>
                    </span>
                    <span className="shrink-0 text-right text-caption text-text-muted tabular-nums">
                      <span className="block">
                        {relativeTime(s.updated_at)}
                      </span>
                      <span className="block">{usd(s.cost_usd)}</span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <p className="rounded-xl border border-dashed px-4 py-6 text-center text-small text-text-muted">
              Your sessions will appear here.
            </p>
          )}
        </section>
      </div>
      <NewProjectDialog
        open={dialog.open}
        initialSource={dialog.source}
        onOpenChange={(open) => setDialog((d) => ({ ...d, open }))}
        onCreated={(p) => setLastProject(p.id)}
      />
    </div>
  );
}
