import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { memoryLabel, SettingsPage } from "@/components/settings/settings-page";
import { ApiError } from "@/lib/api/client";

const mutate = vi.fn();
const refetch = vi.fn();
let app: Record<string, unknown>;
let isAdmin = true;

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/hooks", () => ({
  useIsAdmin: () => isAdmin,
  useMe: () => ({
    data: { email: "admin@example.com", auth_mode: "password", llm_mode: "live", has_provider_key: true },
  }),
}));
vi.mock("@/components/settings/provider-keys", () => ({ ProviderKeys: () => <p>Provider keys</p> }));
vi.mock("@/components/settings/use-app-settings", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useAppSettings: () => app,
  useSaveSessionDefaults: () => ({ mutate, isPending: false, variables: undefined }),
}));

const data = (autoApprove = false) => ({
  session_defaults: { auto_approve_plans: autoApprove },
  sandbox: { image: "coding-agent-sandbox:latest", cpus: 2, memory: "4g", network: "bridge", idle_minutes: 30 },
  budgets: {
    task_usd: "2.00",
    session_usd: "10",
    month_usd: "100",
    month_spent_usd: "0.750000",
    month_start: "2026-12-01T00:00:00Z",
  },
  about: { version: "0.1.0", python: "3.12.9", schema_revision: "0021_settings", llm_mode: "live" },
});

const section = (name: string) => screen.getByRole("region", { name });

describe("SettingsPage: the plan 7.4 sections (ADR 0044)", () => {
  beforeEach(() => {
    isAdmin = true;
    mutate.mockReset();
    refetch.mockReset();
    app = { isPending: false, isError: false, data: data(), refetch };
  });
  afterEach(cleanup);

  it("has General, Providers, Sandbox, Budgets and About", () => {
    render(<SettingsPage />);
    const titles = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(titles).toEqual(["General", "Providers", "Sandbox", "Budgets", "About"]);
  });

  it("shows people who signed up only what is theirs (ADR 0047)", () => {
    isAdmin = false;
    render(<SettingsPage />);
    const titles = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent);
    expect(titles).toEqual(["General", "Sandbox", "Budgets", "About"]);
    expect(screen.queryByRole("switch", { name: "Auto-approve plans" })).toBeNull();
    expect(document.body.textContent).not.toMatch(/\.env|SANDBOX_|_BUDGET_USD|README/);
    expect(within(section("Budgets")).getByText("$0.75 of $100.00")).toBeInTheDocument();
  });

  it("shows the sandbox limits in words", () => {
    render(<SettingsPage />);
    const s = within(section("Sandbox"));
    expect(s.getByText("2 CPUs")).toBeInTheDocument();
    expect(s.getByText("4 GB")).toBeInTheDocument();
    expect(s.getByText("On")).toBeInTheDocument();
    expect(s.getByText("30 minutes")).toBeInTheDocument();
    expect(s.getByText("coding-agent-sandbox:latest")).toBeInTheDocument();
    expect(s.getByText("SANDBOX_IDLE_MINUTES")).toBeInTheDocument();
  });

  it("shows the month spend against the budgets", () => {
    render(<SettingsPage />);
    const b = within(section("Budgets"));
    expect(b.getByText("$0.75 of $100.00")).toBeInTheDocument();
    expect(b.getByText("$10.00")).toBeInTheDocument();
    expect(b.getByText("$2.00")).toBeInTheDocument();
    expect(b.queryByText("Limit reached")).toBeNull();
    expect(b.getByRole("link", { name: "Usage" })).toHaveAttribute("href", "/usage");
  });

  it("says when the month budget is used up", () => {
    app = { ...app, data: { ...data(), budgets: { ...data().budgets, month_spent_usd: "100.5" } } };
    render(<SettingsPage />);
    expect(within(section("Budgets")).getByText("Limit reached")).toBeInTheDocument();
  });

  it("shows versions and links in About, without the old .env-only note", () => {
    render(<SettingsPage />);
    const a = within(section("About"));
    expect(a.getByText("0.1.0")).toBeInTheDocument();
    expect(a.getByText("0021_settings")).toBeInTheDocument();
    expect(a.getByRole("link", { name: "API reference" })).toHaveAttribute("href", "/api/v1/docs");
    expect(screen.queryByText(/backend\/config\/models\.yaml/)).toBeNull();
    expect(within(section("General")).getByRole("link", { name: "Models" })).toHaveAttribute("href", "/models");
  });

  it("saves the auto-approve default for new sessions", () => {
    render(<SettingsPage />);
    const sw = screen.getByRole("switch", { name: "Auto-approve plans" });
    expect(sw).not.toBeChecked();
    expect(sw).toHaveAccessibleDescription(/New sessions start building as soon as their plan is ready/);
    fireEvent.click(sw);
    expect(mutate).toHaveBeenCalledOnce();
    expect(mutate.mock.calls[0][0]).toEqual({ auto_approve_plans: true });
  });

  it("shows a saved default as on", () => {
    app = { ...app, data: data(true) };
    render(<SettingsPage />);
    expect(screen.getByRole("switch", { name: "Auto-approve plans" })).toBeChecked();
  });

  it("shows a load error once, with Try again only when it can help", () => {
    app = { isPending: false, isError: true, error: new ApiError(500, "http_500", "The server had a problem."), refetch };
    const { unmount } = render(<SettingsPage />);
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(screen.getByRole("switch", { name: "Auto-approve plans" })).toBeDisabled();
    expect(within(section("Sandbox")).getByText("Not loaded.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(refetch).toHaveBeenCalledOnce();
    unmount();

    app = { isPending: false, isError: true, error: new ApiError(404, "not_found", "Not found"), refetch };
    render(<SettingsPage />);
    expect(screen.getByRole("alert")).toHaveTextContent("Some settings could not be loaded: Not found");
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });
});

describe("memoryLabel", () => {
  it("reads Docker's memory notation", () => {
    expect(memoryLabel("4g")).toBe("4 GB");
    expect(memoryLabel("512m")).toBe("512 MB");
    expect(memoryLabel("1.5G")).toBe("1.5 GB");
    expect(memoryLabel("2gb")).toBe("2 GB");
    expect(memoryLabel("1073741824")).toBe("1073741824");
  });
});

describe("useSaveSessionDefaults", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("PUTs the default as JSON and keeps the reply as the page data", async () => {
    const { useSaveSessionDefaults } =
      await vi.importActual<typeof import("@/components/settings/use-app-settings")>("@/components/settings/use-app-settings");
    const reply = data(true);
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(reply), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient();
    const { result } = renderHook(() => useSaveSessionDefaults(), {
      wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
    });
    await act(() => result.current.mutateAsync({ auto_approve_plans: true }));
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/v1/settings/session-defaults");
    expect(init).toMatchObject({ method: "PUT", credentials: "same-origin", body: '{"auto_approve_plans":true}' });
    await waitFor(() => expect(qc.getQueryData(["app-settings"])).toEqual(reply));
  });

  it("turns an error reply into the server's message", async () => {
    const { useSaveSessionDefaults } =
      await vi.importActual<typeof import("@/components/settings/use-app-settings")>("@/components/settings/use-app-settings");
    const body = { error: { code: "bad", message: "Nope" } };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status: 400 })));
    const qc = new QueryClient();
    const { result } = renderHook(() => useSaveSessionDefaults(), {
      wrapper: ({ children }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>,
    });
    await expect(result.current.mutateAsync({ auto_approve_plans: true })).rejects.toMatchObject({ status: 400, message: "Nope" });
  });
});
