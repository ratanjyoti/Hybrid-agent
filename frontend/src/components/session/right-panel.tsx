"use client";

import { X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { PANEL_TABS, useUi, type PanelTab } from "@/lib/store/ui";
import type { Item } from "@/lib/transcript/reducer";
import { cn } from "@/lib/utils";

import { ChangesTab } from "./changes-tab";
import { FilesTab } from "./files-tab";
import { TasksTab } from "./tasks-tab";
import { TerminalTab } from "./terminal-tab";

export const TAB_LABEL: Record<PanelTab, string> = { changes: "Changes", files: "Files", terminal: "Terminal", tasks: "Tasks" };

/** Right panel (plan 7.4): Changes / Files / Terminal / Tasks. Tabs mount when first opened. */
export function RightPanel({ sessionId, items, changeCount }: { sessionId: string; items: Item[]; changeCount: number }) {
  const tab = useUi((s) => s.panelTab);
  const openTab = useUi((s) => s.openTab);
  const setOpen = useUi((s) => s.setPanelOpen);

  return (
    <section aria-label="Workspace panel" className="flex h-full min-h-0 flex-col bg-background">
      <div className="flex h-[52px] shrink-0 items-center gap-1 border-b px-2">
        <div className="flex min-w-0 items-center gap-0.5 sm:gap-1" role="tablist" aria-label="Panel tabs">
        {PANEL_TABS.map((t, i) => (
          <button
            key={t}
            type="button"
            role="tab"
            id={`panel-tab-${t}`}
            aria-selected={tab === t}
            aria-controls={`panel-${t}`}
            tabIndex={tab === t ? 0 : -1}
            onClick={() => openTab(t)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
                e.preventDefault();
                const next = PANEL_TABS[(i + (e.key === "ArrowRight" ? 1 : PANEL_TABS.length - 1)) % PANEL_TABS.length];
                openTab(next);
                document.getElementById(`panel-tab-${next}`)?.focus();
              }
            }}
            title={`${TAB_LABEL[t]} (Ctrl+${i + 1})`}
            className={cn(
              "relative inline-flex h-9 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-small sm:px-3 text-text-muted transition-colors hover:text-text",
              tab === t && "font-medium text-text after:absolute after:inset-x-2 after:-bottom-[9px] after:h-0.5 after:rounded-full after:bg-brand",
            )}
          >
            {TAB_LABEL[t]}
            {t === "changes" && changeCount > 0 && (
              <span className="rounded-full bg-surface-3 px-1.5 text-caption tabular-nums">{changeCount}</span>
            )}
          </button>
        ))}
        </div>
        <Button variant="ghost" size="icon" className="ml-auto" onClick={() => setOpen(false)} aria-label="Close panel (Ctrl+J)">
          <X className="size-4" />
        </Button>
      </div>
      <div id={`panel-${tab}`} role="tabpanel" aria-labelledby={`panel-tab-${tab}`} className="min-h-0 flex-1">
        {tab === "changes" && <ChangesTab sessionId={sessionId} />}
        {tab === "files" && <FilesTab sessionId={sessionId} />}
        {tab === "terminal" && <TerminalTab sessionId={sessionId} items={items} />}
        {tab === "tasks" && <TasksTab sessionId={sessionId} />}
      </div>
    </section>
  );
}
