"use client";

import { FolderGit2, FolderUp, GitBranch, Info, MessageSquare, Plus, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { EmptyState } from "@/components/common/empty-state";
import { ListSkeleton } from "@/components/common/skeletons";
import { StatusDot } from "@/components/common/status";
import { NewProjectDialog, type Source } from "@/components/projects/new-project-dialog";
import { Composer, type ComposerHandle } from "@/components/session/composer";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select";
import { errorMessage } from "@/lib/api/client";
import { useChatProject, useCreateSession, useMe, useProjects, useRecentSessions, type Mode, type Policy } from "@/lib/api/hooks";
import { relativeTime, sessionStatus, usd } from "@/lib/format";
import { useUi } from "@/lib/store/ui";

const STARTERS = ["Explain this codebase", "Add tests to this project", "Fix failing tests", "Review the code"];
/** With no project: questions are answered in the session; a request to build something new starts a project. */
const CHAT_STARTERS = ["Build a Ludo game", "Build a Next.js todo app", "Explain how HTTPS works", "Compare Python and Go"];
const NEW_PROJECT = "__new__";
/**
 * Picker value for "No project" (ADR 0038), Home's default. Ask mode answers only. Plan and build mode answer
 * questions too, and give a request to build something new its own new project.
 */
export const CHAT = "__chat__";

/** The page's top-level element (a child of body) that holds `el`. */
function pageOf(el: HTMLElement | null): HTMLElement | null {
  let node = el;
  while (node?.parentElement && node.parentElement !== document.body) node = node.parentElement;
  return node?.parentElement === document.body ? node : null;
}

export function Home() {
  const router = useRouter();
  const me = useMe();
  const projects = useProjects();
  const recent = useRecentSessions(8);
  const create = useCreateSession();
  const chatProject = useChatProject();
  // Settings holds the defaults (pages-config-07): a change in this composer is for this message only and does not
  // overwrite them. After a session starts, Home goes back to the defaults.
  const defaultMode = useUi((s) => s.mode);
  const defaultPolicy = useUi((s) => s.policy);
  const [modeChoice, setModeChoice] = useState<Mode | null>(null);
  const [policyChoice, setPolicyChoice] = useState<Policy | null>(null);
  const mode = modeChoice ?? defaultMode;
  const policy = policyChoice ?? defaultPolicy;
  const homeProject = useUi((s) => s.homeProject);
  // ADR 0038: a new session starts with no project. "Open" on the Projects page, a new project and /clear hand
  // Home a project once.
  const [picked, setPicked] = useState<string>(CHAT);
  const [dialog, setDialog] = useState<{ open: boolean; source: Source }>({
    open: false,
    source: "empty",
  });
  const [error, setError] = useState<string | null>(null);
  const composer = useRef<ComposerHandle>(null);
  const pickerTrigger = useRef<HTMLButtonElement>(null);
  const [pickerOpen, setPickerOpen] = useState(false);

  // While the project picker is open, Radix hides the rest of the page with aria-hidden only, which leaves it
  // focusable (axe aria-hidden-focus, ux-a11y-05). Making the page inert for that time hides it properly. This runs
  // after the picker has taken focus; closing undoes it at once (onOpenChange), before focus returns to the trigger.
  useEffect(() => {
    if (!pickerOpen) return;
    const page = pageOf(pickerTrigger.current);
    page?.setAttribute("inert", "");
    return () => page?.removeAttribute("inert");
  }, [pickerOpen]);

  if (homeProject && homeProject !== picked) setPicked(homeProject); // taken during render, then cleared below
  useEffect(() => {
    if (homeProject) useUi.getState().setHomeProject(null);
  }, [homeProject]);

  const list = projects.data?.items ?? [];
  const pickedProject = picked === CHAT ? undefined : list.find((p) => p.id === picked);
  // A project that is gone (deleted) falls back to no project once the list has loaded.
  const chat = picked === CHAT || (projects.isSuccess && !pickedProject);
  const projectId = !chat && pickedProject?.status === "ready" ? pickedProject.id : "";
  const importing = !chat && pickedProject && pickedProject.status !== "ready" ? pickedProject : undefined;

  const openDialog = (source: Source) => setDialog({ open: true, source });

  const banner = me.data && !me.data.has_provider_key && (
    <div role="note" className="flex items-start gap-3 rounded-xl border border-info/30 bg-info-soft px-4 py-3 text-small text-info-text">
      <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
      <p>
        {!me.data.is_admin ? (
          me.data.llm_mode === "fake" ? (
            <>
              <strong className="font-semibold">Demo mode.</strong> Replies come from scripts, not real models.
            </>
          ) : (
            <>This site has no working model right now, so the agent cannot answer.</>
          )
        ) : me.data.llm_mode === "fake" ? (
          <>
            <strong className="font-semibold">Demo mode.</strong> Replies come from scripts, not real models, and cost nothing. Add a model
            key to <code className="font-mono">.env</code> and set <code className="font-mono">LLM_MODE=live</code> to use real models.{" "}
          </>
        ) : (
          <>
            Add a model key to <code className="font-mono">.env</code> to start. Demo mode works without keys.{" "}
          </>
        )}
        {me.data.is_admin && (
          <Link href="/settings#providers" className="font-medium underline">
            How to
          </Link>
        )}
      </p>
    </div>
  );

  const projectPicker = (
    <Select
      value={chat ? CHAT : picked}
      onValueChange={(v) => (v === NEW_PROJECT ? openDialog("empty") : setPicked(v))}
      onOpenChange={(open) => {
        if (!open) pageOf(pickerTrigger.current)?.removeAttribute("inert");
        setPickerOpen(open);
      }}
    >
      <SelectTrigger
        ref={pickerTrigger}
        className="h-8 w-auto max-w-[220px] gap-1.5 border-none bg-surface-2 text-small shadow-none"
        aria-label="Project"
      >
        {!chat && <FolderGit2 className="size-4 text-text-muted" aria-hidden />}
        <SelectValue placeholder="Choose a project" />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={CHAT}>
          <MessageSquare className="size-4" aria-hidden /> No project
        </SelectItem>
        <SelectSeparator />
        {list.map((p) => (
          <SelectItem key={p.id} value={p.id} disabled={p.status !== "ready"}>
            {p.name}
            {p.status !== "ready" && <span className="text-text-muted"> · {p.status === "failed" ? "import failed" : "importing..."}</span>}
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
        <h1 className="text-center text-greeting font-semibold">What do you want to build or ask?</h1>
        {banner}
        <div className="space-y-3">
          <Composer
            ref={composer}
            autoFocus
            placeholder={chat ? (mode === "ask" ? "Ask anything..." : "Ask anything, or describe what to build...") : undefined}
            projectId={projectId || undefined}
            mode={mode}
            policy={policy}
            onModeChange={setModeChoice}
            onPolicyChange={setPolicyChoice}
            disabled={(!chat && !projectId) || create.isPending || chatProject.isPending}
            left={projectPicker}
            hint={
              chatProject.isPending
                ? "Getting ready (first time only)..."
                : chat
                  ? mode === "ask"
                    ? "No project, Ask mode: the agent answers here and changes no files."
                    : "No project: questions are answered here. A request to build something new gets a new project."
                  : importing
                    ? `${importing.name} is ${importing.status === "failed" ? "not imported: " + (importing.error ?? "the import failed") : "being imported..."}`
                    : undefined
            }
            onClientCommand={(cmd) => setError(`${cmd} works inside a session.`)}
            onSubmit={async (v) => {
              setError(null);
              try {
                const target = chat ? (await chatProject.mutateAsync()).id : projectId;
                const res = await create.mutateAsync({ projectId: target, ...v });
                setModeChoice(null);
                setPolicyChoice(null);
                router.push(`/s/${res.session.id}`);
              } catch (err) {
                setError(errorMessage(err));
                throw err;
              }
            }}
          />
          {error && (
            <p role="alert" className="rounded-lg bg-danger-soft px-3 py-2 text-small text-danger-text">
              {error}
            </p>
          )}
          <div className="flex flex-wrap justify-center gap-2" aria-label="Starters">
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
        {!noProjects && (
          <div className="-mt-4 flex flex-wrap items-center justify-center gap-x-1 gap-y-2 text-small text-text-muted">
            <span className="mr-1">Add a project:</span>
            <Button variant="ghost" size="sm" onClick={() => openDialog("git")}>
              <GitBranch className="size-4" aria-hidden /> GitHub repo
            </Button>
            <Button variant="ghost" size="sm" onClick={() => openDialog("zip")}>
              <FolderUp className="size-4" aria-hidden /> Folder or zip
            </Button>
            <Button variant="ghost" size="sm" onClick={() => openDialog("empty")}>
              <Sparkles className="size-4" aria-hidden /> Template
            </Button>
          </div>
        )}
        {noProjects && (
          <div className="rounded-2xl border bg-surface">
            <EmptyState
              icon={FolderGit2}
              title="Create your first project"
              description="To have the agent write and change code, give it a project: a GitHub repository, a folder or zip of your code, or a fresh template."
              action={
                <div className="flex flex-wrap justify-center gap-2">
                  <Button variant="outline" onClick={() => openDialog("git")}>
                    <GitBranch className="size-4" aria-hidden /> GitHub repo
                  </Button>
                  <Button variant="outline" onClick={() => openDialog("zip")}>
                    <FolderUp className="size-4" aria-hidden /> Folder or zip
                  </Button>
                  <Button onClick={() => openDialog("empty")}>
                    <Sparkles className="size-4" aria-hidden /> Start from a template
                  </Button>
                </div>
              }
            />
          </div>
        )}

        <section aria-labelledby="recent-heading" className="space-y-2">
          <div className="flex items-center justify-between">
            <h2 id="recent-heading" className="text-small font-medium text-text-muted">
              Recent sessions
            </h2>
            <button type="button" onClick={() => useUi.getState().setPalette(true)} className="text-small text-brand-text hover:underline">
              See all
            </button>
          </div>
          {recent.isPending ? (
            <ListSkeleton rows={4} />
          ) : recent.data?.items.length ? (
            <ul className="divide-y overflow-hidden rounded-xl border bg-surface">
              {recent.data.items.map((s) => (
                <li key={s.id}>
                  <Link href={`/s/${s.id}`} className="flex items-center gap-3 px-4 py-2.5 transition-colors hover:bg-surface-2">
                    <StatusDot status={s.status} hasRun={s.last_seq > 0} />
                    <span className="min-w-0 flex-1">
                      {/* Long names are cut with an ellipsis and shown whole on hover (plan 7.2). */}
                      <span className="block truncate text-body" title={s.title || "New session"}>
                        {s.title || "New session"}
                      </span>
                      <span className="block truncate text-caption text-text-muted" title={s.project_name ?? undefined}>
                        {s.project_name} · {sessionStatus(s.status, s.last_seq > 0).label}
                      </span>
                    </span>
                    <span className="shrink-0 text-right text-caption text-text-muted tabular-nums">
                      <span className="block">{relativeTime(s.updated_at)}</span>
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
        onCreated={(p) => setPicked(p.id)}
      />
    </div>
  );
}
