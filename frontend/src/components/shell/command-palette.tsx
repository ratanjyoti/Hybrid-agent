"use client";

import {
  BarChart3,
  Boxes,
  FileSearch,
  FlaskConical,
  FolderGit2,
  MessageSquare,
  Moon,
  PanelRight,
  Plus,
  Settings,
  type LucideIcon,
} from "lucide-react";
import { useParams, useRouter } from "next/navigation";

import {
  Command,
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandShortcut,
} from "@/components/ui/command";
import { useIsAdmin, useRecentSessions } from "@/lib/api/hooks";
import { useUi } from "@/lib/store/ui";
import { applyTheme, readThemePreference, resolveDark } from "@/lib/theme";

/** Fired by the palette and handled by the session workspace ("Run tests"). */
export const RUN_TESTS_EVENT = "ca:run-tests";

/** The sidebar's pages, so "usage" or "models" finds the page and not a session that happens to match. */
const PAGES: { href: string; label: string; icon: LucideIcon; admin?: boolean }[] = [
  { href: "/projects", label: "Projects", icon: FolderGit2 },
  { href: "/usage", label: "Usage", icon: BarChart3 },
  { href: "/models", label: "Models", icon: Boxes },
  { href: "/evals", label: "Evals", icon: FlaskConical, admin: true },
  { href: "/settings", label: "Settings", icon: Settings },
];

/** Ctrl/Cmd+K (plan 7.6): new session, switch session, open file, run tests, toggle theme, and the sidebar's pages. */
export function CommandPalette() {
  const open = useUi((s) => s.paletteOpen);
  const setOpen = useUi((s) => s.setPalette);
  const openTab = useUi((s) => s.openTab);
  const router = useRouter();
  const params = useParams<{ sessionId?: string }>();
  const inSession = Boolean(params?.sessionId);
  const recent = useRecentSessions(20);
  const isAdmin = useIsAdmin();

  const run = (fn: () => void) => {
    setOpen(false);
    fn();
  };

  return (
    <CommandDialog
      open={open}
      onOpenChange={setOpen}
      title="Command palette"
      description="Search for a command"
    >
      <Command>
        <CommandInput placeholder="Type a command or search sessions..." />
        <CommandList>
          <CommandEmpty>Nothing found.</CommandEmpty>
          <CommandGroup heading="Actions">
            <CommandItem onSelect={() => run(() => router.push("/"))}>
              <Plus aria-hidden /> New session
            </CommandItem>
            {inSession && (
              <>
                <CommandItem onSelect={() => run(() => openTab("files"))}>
                  <FileSearch aria-hidden /> Open file
                </CommandItem>
                <CommandItem
                  onSelect={() =>
                    run(() => window.dispatchEvent(new Event(RUN_TESTS_EVENT)))
                  }
                >
                  <FlaskConical aria-hidden /> Run tests
                </CommandItem>
                <CommandItem
                  onSelect={() => run(() => useUi.getState().togglePanel())}
                >
                  <PanelRight aria-hidden /> Toggle panel
                  <CommandShortcut>Ctrl J</CommandShortcut>
                </CommandItem>
              </>
            )}
            <CommandItem
              onSelect={() =>
                run(() => {
                  const dark = resolveDark(readThemePreference());
                  applyTheme(dark ? "light" : "dark");
                })
              }
            >
              <Moon aria-hidden /> Toggle theme
            </CommandItem>
          </CommandGroup>
          <CommandGroup heading="Go to">
            {PAGES.filter((p) => isAdmin || !p.admin).map(({ href, label, icon: Icon }) => (
              <CommandItem key={href} value={`Go to ${label}`} onSelect={() => run(() => router.push(href))}>
                <Icon aria-hidden /> {label}
              </CommandItem>
            ))}
          </CommandGroup>
          {(recent.data?.items.length ?? 0) > 0 && (
            <CommandGroup heading="Switch session">
              {recent.data!.items.map((s) => (
                <CommandItem
                  key={s.id}
                  value={`${s.title} ${s.id}`}
                  onSelect={() => run(() => router.push(`/s/${s.id}`))}
                >
                  <MessageSquare aria-hidden />
                  <span className="truncate">{s.title || "New session"}</span>
                  <span className="ml-auto truncate text-caption text-text-muted">
                    {s.project_name}
                  </span>
                </CommandItem>
              ))}
            </CommandGroup>
          )}
        </CommandList>
      </Command>
    </CommandDialog>
  );
}
