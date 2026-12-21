"use client";

import { Menu } from "lucide-react";
import { usePathname } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { useUi } from "@/lib/store/ui";
import { useHydrated, useMedia } from "@/lib/use-dark";

import { CommandPalette } from "./command-palette";
import { APP_NAME, Sidebar } from "./sidebar";
import { WorkerBanner } from "./worker-banner";

export const SHORTCUTS: [string, string][] = [
  ["Ctrl/Cmd + K", "Command palette"],
  ["Ctrl/Cmd + B", "Toggle the sidebar"],
  ["Ctrl/Cmd + J", "Toggle the right panel"],
  ["Ctrl/Cmd + 1-4", "Changes, Files, Terminal, Tasks"],
  ["Enter", "Send the message"],
  ["Shift + Enter", "New line in the message"],
  ["Esc", "Stop the agent while it runs"],
  ["a / s / d", "Allow once, allow for the session, deny (approval card focused)"],
  ["?", "Show these shortcuts"],
];

/** Widths where the sidebar starts as the 56 px rail (plan 7.9: 900-1279 px). */
export const RAIL_QUERY = "(min-width: 900px) and (max-width: 1279px)";

export function isTyping(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  return el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) || Boolean(el.closest(".monaco-editor, .xterm"));
}

function ShortcutsDialog() {
  const open = useUi((s) => s.shortcutsOpen);
  const setOpen = useUi((s) => s.setShortcuts);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Keyboard shortcuts</DialogTitle>
          <DialogDescription>Everything in the app works from the keyboard.</DialogDescription>
        </DialogHeader>
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-small">
          {SHORTCUTS.map(([keys, what]) => (
            <div key={keys} className="contents">
              <dt>
                <kbd className="rounded-md border bg-surface-2 px-1.5 py-0.5 font-mono text-caption">{keys}</kbd>
              </dt>
              <dd className="text-text-muted">{what}</dd>
            </div>
          ))}
        </dl>
      </DialogContent>
    </Dialog>
  );
}

/** The shell around every screen except sign-in (plan 7.4): sidebar, main area, palette, global shortcuts. */
export function ShellSkeleton() {
  return (
    <div className="flex h-dvh" aria-busy="true">
      <div className="hidden w-14 shrink-0 border-r bg-sidebar min-[900px]:block min-[1280px]:w-[264px]" />
      <div className="flex-1" />
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const hydrated = useHydrated();
  if (!hydrated) return <ShellSkeleton />;
  return <Shell>{children}</Shell>;
}

function Shell({ children }: { children: ReactNode }) {
  const mobileOpen = useUi((s) => s.mobileNavOpen);
  const setMobileOpen = useUi((s) => s.setMobileNav);
  const pathname = usePathname();
  const inSession = pathname.startsWith("/s/");
  const narrow = useMedia(RAIL_QUERY);
  // At rail widths the sidebar starts collapsed. Opening it there is kept apart from the saved choice, so it does
  // not change how the sidebar looks on a wide screen.
  const [railOpen, setRailOpen] = useState(false);

  useEffect(() => {
    void useUi.persist.rehydrate();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      const ui = useUi.getState();
      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        ui.setPalette(!ui.paletteOpen);
      } else if (mod && e.key.toLowerCase() === "b") {
        e.preventDefault();
        if (window.matchMedia(RAIL_QUERY).matches) setRailOpen((o) => !o);
        else ui.toggleSidebar();
      } else if (e.key === "?" && !mod && !isTyping(e.target)) {
        e.preventDefault();
        ui.setShortcuts(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="flex h-dvh overflow-hidden">
      <a
        href="#main"
        className="sr-only z-50 rounded-md bg-surface font-medium text-text focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:border focus:px-3 focus:py-2 focus:shadow-[var(--shadow-menu)]"
      >
        Skip to content
      </a>
      <div className="hidden min-[900px]:flex">
        <Sidebar collapsed={narrow ? !railOpen : undefined} onToggle={narrow ? () => setRailOpen((o) => !o) : undefined} />
      </div>
      <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
        <SheetContent side="left" className="w-[288px] max-w-[85vw] p-0" showCloseButton={false}>
          <SheetTitle className="sr-only">Navigation</SheetTitle>
          <Sidebar mobile onNavigate={() => setMobileOpen(false)} />
        </SheetContent>
      </Sheet>
      <div className="flex min-w-0 flex-1 flex-col">
        {!inSession && (
          <header className="flex h-12 shrink-0 items-center gap-2 border-b px-3 min-[900px]:hidden">
            <Button variant="ghost" size="icon" className="size-10" aria-label="Open navigation" onClick={() => setMobileOpen(true)}>
              <Menu className="size-5" />
            </Button>
            <span className="font-semibold">{APP_NAME}</span>
          </header>
        )}
        <WorkerBanner />
        <main id="main" tabIndex={-1} className="flex min-h-0 flex-1 flex-col focus:outline-none">
          {children}
        </main>
      </div>
      <CommandPalette />
      <ShortcutsDialog />
    </div>
  );
}
