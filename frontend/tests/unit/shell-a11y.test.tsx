import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ProviderKeys } from "@/components/settings/provider-keys";
import { AppShell, RAIL_QUERY } from "@/components/shell/app-shell";
import { Sidebar } from "@/components/shell/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useUi } from "@/lib/store/ui";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({ usePathname: () => "/projects" }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/components/shell/session-list", () => ({ SessionList: () => null }));
vi.mock("@/components/shell/command-palette", () => ({ CommandPalette: () => null }));
let isAdmin = true;
let workerOnline: boolean | undefined = true;
vi.mock("@/lib/api/hooks", () => ({
  useIsAdmin: () => isAdmin,
  useServiceStatus: () => ({ data: workerOnline === undefined ? undefined : { signup_enabled: true, worker_online: workerOnline } }),
  useMe: () => ({ data: { email: "admin@example.com", auth_mode: "password" } }),
  useLogout: () => ({ mutate: vi.fn() }),
  useProviderKeys: () => ({
    isPending: false,
    isError: false,
    data: {
      items: [
        { name: "OPENAI_API_KEY", label: "OpenAI", source: null, last4: "", updated_at: null },
        { name: "NVIDIA_API_KEY", label: "NVIDIA NIM", source: "env", last4: "abcd", updated_at: null },
      ],
    },
  }),
  useSetProviderKey: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

let railWidth = false;
beforeEach(() => {
  railWidth = false;
  isAdmin = true;
  workerOnline = true;
  useUi.setState({ sidebarCollapsed: false });
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query === RAIL_QUERY ? railWidth : false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
});
afterEach(cleanup);

const withTooltips = (ui: ReactNode) => render(<TooltipProvider>{ui}</TooltipProvider>);
const ctrlB = () => act(() => void fireEvent.keyDown(window, { key: "b", ctrlKey: true }));

describe("Account menu name (QA findings ux-a11y-10, ask-chat-07)", () => {
  it("starts with the email the button shows", () => {
    withTooltips(<Sidebar />);
    const button = screen.getByRole("button", { name: /account menu/i });
    expect(button).toHaveTextContent("admin@example.com");
    expect(button.getAttribute("aria-label")?.startsWith("admin@example.com")).toBe(true);
  });

  it("is 'Account menu' on the rail, where only the icon shows", () => {
    withTooltips(<Sidebar collapsed onToggle={() => {}} />);
    expect(screen.getByRole("button", { name: "Account menu" })).not.toHaveTextContent("admin@example.com");
  });
});

describe("Provider key buttons (QA finding ux-a11y-10)", () => {
  it("name starts with the visible text", () => {
    render(<ProviderKeys />);
    expect(screen.getByRole("button", { name: "Add key for OpenAI" })).toHaveTextContent("Add key");
    expect(screen.getByRole("button", { name: "Replace NVIDIA NIM key" })).toHaveTextContent("Replace");
  });
});

describe("Sidebar width (QA finding ux-a11y-09)", () => {
  it("the shell's choice wins over the saved one, and its toggle is used", () => {
    const onToggle = vi.fn();
    withTooltips(<Sidebar collapsed onToggle={onToggle} />);
    expect(screen.queryByRole("searchbox", { name: "Search sessions" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Expand sidebar (Ctrl+B)" }));
    expect(onToggle).toHaveBeenCalledOnce();
    expect(useUi.getState().sidebarCollapsed).toBe(false);
  });

  it("between 900 and 1279 px the sidebar starts as the rail, and Ctrl+B opens it without changing the saved choice", () => {
    railWidth = true;
    withTooltips(<AppShell>page</AppShell>);
    expect(screen.getByRole("button", { name: "Expand sidebar (Ctrl+B)" })).toBeInTheDocument();
    ctrlB();
    expect(screen.getByRole("button", { name: "Collapse sidebar (Ctrl+B)" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search sessions" })).toBeInTheDocument();
    expect(useUi.getState().sidebarCollapsed).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar (Ctrl+B)" }));
    expect(screen.getByRole("button", { name: "Expand sidebar (Ctrl+B)" })).toBeInTheDocument();
  });

  it("on wide screens the saved choice applies and Ctrl+B saves it", () => {
    withTooltips(<AppShell>page</AppShell>);
    expect(screen.getByRole("button", { name: "Collapse sidebar (Ctrl+B)" })).toBeInTheDocument();
    ctrlB();
    expect(useUi.getState().sidebarCollapsed).toBe(true);
    expect(screen.getByRole("button", { name: "Expand sidebar (Ctrl+B)" })).toBeInTheDocument();
  });

  it("the skip link gets its padding when it shows (QA finding ux-a11y-11)", () => {
    withTooltips(<AppShell>page</AppShell>);
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(skip.className).toMatch(/focus:px-3/);
    expect(skip.className).toMatch(/focus:py-2/);
    expect(skip.className).not.toMatch(/(^|\s)px-3(\s|$)/);
  });
});

describe("Visitor accounts (ADR 0047)", () => {
  it("Evals is in the sidebar for the admin only", () => {
    const { unmount } = withTooltips(<Sidebar />);
    expect(screen.getByRole("link", { name: "Evals" })).toHaveAttribute("href", "/evals");
    unmount();
    isAdmin = false;
    withTooltips(<Sidebar />);
    expect(screen.queryByRole("link", { name: "Evals" })).toBeNull();
    expect(screen.getByRole("link", { name: "Projects" })).toBeInTheDocument();
  });

  it("says when the agent is offline, and nothing while that is unknown", () => {
    for (const state of [true, undefined]) {
      workerOnline = state;
      const { unmount } = withTooltips(<AppShell>page</AppShell>);
      expect(screen.queryByText(/agent is offline/)).toBeNull();
      unmount();
    }
    workerOnline = false;
    withTooltips(<AppShell>page</AppShell>);
    expect(screen.getByRole("status")).toHaveTextContent("The agent is offline right now");
  });
});
