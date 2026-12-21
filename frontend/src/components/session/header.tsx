"use client";

import { Download, GitBranch, GitMerge, GitPullRequest, Menu, MoreHorizontal, PanelRight, Pencil, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";

import { StatusPill } from "@/components/common/status";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { errorMessage } from "@/lib/api/client";
import { useDeleteSession, usePatchSession, useUsage, type Session } from "@/lib/api/hooks";
import { usd } from "@/lib/format";
import { useUi } from "@/lib/store/ui";
import { toMarkdown, type Item } from "@/lib/transcript/reducer";

import { useWorkspaceActions } from "./actions";

/** Cost chip (plan 7.5). The full breakdown by role and model arrives with M8. */
export function CostChip({ session, open, onOpenChange }: { session: Session; open?: boolean; onOpenChange?: (o: boolean) => void }) {
  const [shown, setShown] = useState(false);
  const isOpen = open ?? shown;
  const setOpen = (o: boolean) => (onOpenChange ? onOpenChange(o) : setShown(o));
  const usage = useUsage({ session_id: session.id, from: session.created_at.slice(0, 10) }, isOpen);
  const cost = Number(session.cost_usd);
  const frontier = Number(session.est_frontier_cost_usd);
  const saving = frontier > cost ? frontier - cost : 0;
  const u = usage.data;
  return (
    <Popover open={isOpen} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="inline-flex h-7 items-center rounded-full border px-2.5 text-caption font-medium tabular-nums transition-colors hover:bg-surface-2 max-[899px]:h-10"
          aria-label={`Session cost ${usd(cost)}. Show details`}
          data-testid="cost-chip"
        >
          {usd(cost)}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 space-y-3 text-small" data-testid="cost-popover">
        <p className="font-medium">Session cost</p>
        <dl className="grid grid-cols-[1fr_auto] gap-y-1 tabular-nums">
          <dt className="text-text-muted">Spent</dt>
          <dd>{usd(cost, 4)}</dd>
          <dt className="text-text-muted">Frontier-only cost (estimate)</dt>
          <dd>{usd(frontier, 4)}</dd>
          <dt className="text-text-muted">Saving (estimate)</dt>
          <dd className="text-success-text">{usd(saving, 4)}</dd>
          {u && (
            <>
              <dt className="text-text-muted">Cache hits</dt>
              <dd>{u.kpis.cache_hit_rate == null ? "-" : `${Math.round(u.kpis.cache_hit_rate * 100)} %`}</dd>
            </>
          )}
        </dl>
        {usage.isPending ? (
          <p className="text-caption text-text-muted">Loading the breakdown...</p>
        ) : u && u.by_model.length > 0 ? (
          <>
            <table className="w-full tabular-nums" aria-label="Cost by model">
              <thead className="text-left text-caption text-text-muted">
                <tr>
                  <th className="font-medium">Model</th>
                  <th className="text-right font-medium">Tokens in / out</th>
                  <th className="text-right font-medium">Cost</th>
                </tr>
              </thead>
              <tbody>
                {u.by_model.map((m) => (
                  <tr key={m.model_id} className="border-t">
                    <td className="max-w-32 truncate py-1" title={m.display_name}>
                      {m.display_name}
                    </td>
                    <td className="py-1 text-right text-caption">
                      {compact(m.input_tokens + m.cached_tokens)} / {compact(m.output_tokens)}
                    </td>
                    <td className="py-1 text-right">{usd(m.cost_usd, 4)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <table className="w-full tabular-nums" aria-label="Cost by role">
              <thead className="text-left text-caption text-text-muted">
                <tr>
                  <th className="font-medium">Role</th>
                  <th className="text-right font-medium">Calls</th>
                  <th className="text-right font-medium">Cost</th>
                </tr>
              </thead>
              <tbody>
                {u.by_role.map((r) => (
                  <tr key={r.role} className="border-t">
                    <td className="py-1">{r.role.replace(/_/g, " ")}</td>
                    <td className="py-1 text-right">{r.calls}</td>
                    <td className="py-1 text-right">{usd(r.cost_usd, 4)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        ) : null}
        <p className="text-caption text-text-muted">The estimate prices the same tokens at the reference frontier model.</p>
      </PopoverContent>
    </Popover>
  );
}

const compact = (n: number) => (n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

function Title({ session }: { session: Session }) {
  const patch = usePatchSession(session.id);
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(session.title);
  const save = async () => {
    setEditing(false);
    const t = value.trim();
    if (!t || t === session.title) return setValue(session.title);
    try {
      await patch.mutateAsync({ title: t });
    } catch (err) {
      setValue(session.title);
      toast.error(errorMessage(err));
    }
  };
  if (editing)
    return (
      <input
        autoFocus
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onBlur={save}
        onKeyDown={(e) => {
          if (e.key === "Enter") void save();
          if (e.key === "Escape") {
            setValue(session.title);
            setEditing(false);
          }
        }}
        aria-label="Session title"
        maxLength={300}
        className="h-8 min-w-0 flex-1 rounded-md border bg-surface px-2 font-medium max-[899px]:h-10"
      />
    );
  return (
    <h1 className="min-w-0 truncate">
      <button
        type="button"
        onClick={() => {
          setValue(session.title);
          setEditing(true);
        }}
        className="max-w-full truncate rounded-md px-1 text-left font-medium hover:bg-surface-2 max-[899px]:min-h-10"
        title={`${session.title} (click to rename)`}
        data-rename-title
      >
        {session.title || "New session"}
      </button>
    </h1>
  );
}

export function SessionHeader({ session, items, hasRun }: { session: Session; items: Item[]; hasRun: boolean }) {
  const router = useRouter();
  const panelOpen = useUi((s) => s.panelOpen);
  const togglePanel = useUi((s) => s.togglePanel);
  const setMobileNav = useUi((s) => s.setMobileNav);
  const del = useDeleteSession();
  const actions = useWorkspaceActions();
  const branchShort = session.branch?.split("/").pop() ?? "";

  const exportMd = () => {
    const blob = new Blob([toMarkdown(session.title, items)], { type: "text/markdown" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${session.title.replace(/[^\w.-]+/g, "-").slice(0, 60) || "transcript"}.md`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  return (
    <header className="flex h-[52px] shrink-0 items-center gap-2 border-b px-2 min-[900px]:px-4">
      <Button variant="ghost" size="icon" className="size-10 min-[900px]:hidden" aria-label="Open navigation" onClick={() => setMobileNav(true)}>
        <Menu className="size-5" />
      </Button>
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <Title session={session} />
        {session.branch && (
          <span
            className="hidden h-6 shrink-0 items-center gap-1 rounded-full bg-surface-2 px-2 font-mono text-caption text-text-muted min-[1100px]:inline-flex"
            title={`${session.project_name} · ${session.branch}`}
          >
            <GitBranch className="size-3" aria-hidden />
            <span className="max-w-[160px] truncate">
              {session.project_name} · {branchShort}
            </span>
          </span>
        )}
      </div>
      <StatusPill status={session.status} hasRun={hasRun} />
      <CostChip session={session} />
      <Button
        variant={panelOpen ? "secondary" : "ghost"}
        size="icon"
        onClick={togglePanel}
        aria-label={panelOpen ? "Close panel (Ctrl+J)" : "Open panel (Ctrl+J)"}
        aria-pressed={panelOpen}
        title="Changes, files, terminal and tasks (Ctrl+J)"
        className="max-[899px]:size-10"
      >
        <PanelRight className="size-4" />
      </Button>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label="Session actions" className="max-[899px]:size-10">
            <MoreHorizontal className="size-4" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-52">
          <DropdownMenuItem onSelect={() => setTimeout(() => document.querySelector<HTMLButtonElement>("[data-rename-title]")?.click(), 0)}>
            <Pencil aria-hidden /> Rename
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={actions.merge} disabled={actions.running}>
            <GitMerge aria-hidden /> Merge into main
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={actions.push} disabled={actions.running}>
            <GitPullRequest aria-hidden /> Push to GitHub
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={exportMd}>
            <Download aria-hidden /> Export transcript
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            variant="destructive"
            onSelect={() =>
              actions.confirm({
                title: "Delete this session?",
                description: "The conversation and the session's branch are deleted. The project stays.",
                action: "Delete session",
                destructive: true,
                onConfirm: async () => {
                  try {
                    await del.mutateAsync(session.id);
                    router.push("/");
                  } catch (err) {
                    toast.error(errorMessage(err));
                  }
                },
              })
            }
          >
            <Trash2 aria-hidden /> Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </header>
  );
}
