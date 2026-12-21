"use client";

import {
  BarChart3,
  Boxes,
  FlaskConical,
  FolderGit2,
  LogOut,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  Settings,
  UserRound,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";

import { ThemeToggle } from "@/components/shell/theme-toggle";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useIsAdmin, useLogout, useMe } from "@/lib/api/hooks";
import { useUi } from "@/lib/store/ui";
import { cn } from "@/lib/utils";

import { SessionList } from "./session-list";

export const APP_NAME = process.env.NEXT_PUBLIC_APP_NAME ?? "Coding Agent";

const NAV = [
  { href: "/projects", label: "Projects", icon: FolderGit2 },
  { href: "/usage", label: "Usage", icon: BarChart3 },
  { href: "/models", label: "Models", icon: Boxes },
  { href: "/evals", label: "Evals", icon: FlaskConical, admin: true },
  { href: "/settings", label: "Settings", icon: Settings },
];

function Logo() {
  return (
    <span className="flex size-7 shrink-0 items-center justify-center rounded-lg bg-brand text-[13px] font-bold text-primary-foreground" aria-hidden>
      {"</>"}
    </span>
  );
}

function UserMenu({ compact }: { compact: boolean }) {
  const me = useMe();
  const logout = useLogout();
  const email = me.data?.email ?? "";
  const canSignOut = me.data?.auth_mode === "password";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size={compact ? "icon" : "sm"}
          className={cn(!compact && "w-full justify-start gap-2")}
          // The name starts with the visible text (the email), so voice control finds it (WCAG 2.5.3).
          aria-label={compact ? "Account menu" : `${email || "Account"}, account menu`}
        >
          <UserRound className="size-4" aria-hidden />
          {!compact && <span className="truncate">{email || "Account"}</span>}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="start" className="w-56">
        <DropdownMenuLabel className="truncate font-normal text-text-muted">{email || "Local user"}</DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/settings">
            <Settings className="size-4" aria-hidden /> Settings
          </Link>
        </DropdownMenuItem>
        {canSignOut && (
          <DropdownMenuItem onSelect={() => logout.mutate()}>
            <LogOut className="size-4" aria-hidden /> Sign out
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * Left sidebar (plan 7.4): 264 px, collapses to a 56 px rail (Ctrl/Cmd+B). The shell passes `collapsed` and
 * `onToggle` when the width decides (the rail between 900 and 1279 px, plan 7.9); otherwise the saved choice applies.
 */
export function Sidebar({
  mobile = false,
  onNavigate,
  collapsed: collapsedProp,
  onToggle,
}: {
  mobile?: boolean;
  onNavigate?: () => void;
  collapsed?: boolean;
  onToggle?: () => void;
}) {
  const saved = useUi((s) => s.sidebarCollapsed);
  const toggleSaved = useUi((s) => s.toggleSidebar);
  const collapsed = !mobile && (collapsedProp ?? saved);
  const toggle = onToggle ?? toggleSaved;
  const pathname = usePathname();
  const [query, setQuery] = useState("");
  const isAdmin = useIsAdmin();

  const navLink = (item: (typeof NAV)[number]) => {
    const active = pathname === item.href || pathname.startsWith(item.href + "/");
    const link = (
      <Link
        key={item.href}
        href={item.href}
        onClick={onNavigate}
        aria-current={active ? "page" : undefined}
        aria-label={collapsed ? item.label : undefined}
        className={cn(
          "flex h-8 items-center gap-2.5 rounded-md px-2 text-small text-text-muted transition-colors hover:bg-surface-3 hover:text-text max-[899px]:h-10",
          active && "bg-brand-soft text-text",
          collapsed && "justify-center px-0",
        )}
      >
        <item.icon className="size-[18px] shrink-0" aria-hidden />
        {!collapsed && item.label}
      </Link>
    );
    if (!collapsed) return link;
    return (
      <Tooltip key={item.href}>
        <TooltipTrigger asChild>{link}</TooltipTrigger>
        <TooltipContent side="right">{item.label}</TooltipContent>
      </Tooltip>
    );
  };

  return (
    <nav
      aria-label="Main"
      className={cn(
        "flex h-full shrink-0 flex-col gap-3 bg-sidebar p-3",
        mobile ? "w-full" : "border-r",
        !mobile && (collapsed ? "w-14 px-2" : "w-[264px]"),
      )}
    >
      <div className={cn("flex items-center gap-2", collapsed ? "flex-col" : "px-1")}>
        <Link href="/" onClick={onNavigate} className="flex min-w-0 items-center gap-2" aria-label={`${APP_NAME} home`}>
          <Logo />
          {!collapsed && <span className="truncate font-semibold">{APP_NAME}</span>}
        </Link>
        {!mobile && (
          <Button
            variant="ghost"
            size="icon"
            className={cn("text-text-muted", !collapsed && "ml-auto")}
            onClick={toggle}
            aria-label={collapsed ? "Expand sidebar (Ctrl+B)" : "Collapse sidebar (Ctrl+B)"}
            title={collapsed ? "Expand sidebar (Ctrl+B)" : "Collapse sidebar (Ctrl+B)"}
          >
            {collapsed ? <PanelLeftOpen className="size-4" /> : <PanelLeftClose className="size-4" />}
          </Button>
        )}
      </div>

      <Button asChild className={cn("h-9", collapsed ? "size-10 self-center p-0" : "w-full justify-start gap-2")}>
        <Link href="/" onClick={onNavigate} aria-label="New session">
          <Plus className="size-4" aria-hidden />
          {!collapsed && "New session"}
        </Link>
      </Button>

      {!collapsed && (
        <>
          <label className="relative block">
            <span className="sr-only">Search sessions</span>
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-text-muted" aria-hidden />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search sessions"
              className="h-8 w-full rounded-lg border bg-surface pr-2 pl-8 text-small placeholder:text-text-muted focus-visible:border-brand-border max-[899px]:h-10"
            />
          </label>
          <div className="-mx-1 min-h-0 flex-1 overflow-y-auto px-1">
            <h2 className="px-2 pb-1 text-caption font-medium tracking-wide text-text-muted uppercase">Sessions</h2>
            <SessionList query={query} onNavigate={onNavigate} />
          </div>
        </>
      )}
      {collapsed && <div className="flex-1" />}

      <div className={cn("space-y-0.5 border-t pt-2", collapsed && "flex flex-col items-center")}>
        {NAV.filter((item) => isAdmin || !item.admin).map(navLink)}
        <div className={cn("flex items-center gap-1 pt-1", collapsed && "flex-col")}>
          <div className="min-w-0 flex-1">
            <UserMenu compact={collapsed} />
          </div>
          <ThemeToggle compact />
        </div>
      </div>
    </nav>
  );
}
