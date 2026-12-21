import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { Home } from "@/components/home/home";
import { useUi } from "@/lib/store/ui";

const push = vi.fn();
const createSession = vi.fn();
const chatProject = vi.fn();
const projectFiles = vi.fn();
let projects: { id: string; name: string; status: string }[] = [];

const LONG = "Add a slugify(text) function that converts arbitrary text into a URL-friendly slug, plus unit tests for it";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/components/projects/new-project-dialog", () => ({ NewProjectDialog: () => null }));
vi.mock("@/lib/api/hooks", () => ({
  useMe: () => ({ data: { has_provider_key: true, llm_mode: "fake", is_admin: true } }),
  useProjects: () => ({ isSuccess: true, data: { items: projects } }),
  useRecentSessions: () => ({
    isPending: false,
    data: {
      items: [
        {
          id: "s1",
          title: LONG,
          project_name: "a-project-with-a-rather-long-name",
          status: "idle",
          last_seq: 4,
          updated_at: new Date().toISOString(),
          cost_usd: "0.01",
        },
      ],
    },
  }),
  useCreateSession: () => ({ mutateAsync: createSession, isPending: false }),
  useChatProject: () => ({ mutateAsync: chatProject, isPending: false }),
  useFileList: () => ({ data: undefined }),
  useProjectFileList: (id: string, enabled: boolean) => projectFiles(id, enabled),
}));

// Radix Select needs these, which jsdom does not have.
beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

function pick(name: string, option: string) {
  fireEvent.keyDown(screen.getByRole("combobox", { name }), { key: "ArrowDown" });
  fireEvent.click(screen.getByRole("option", { name: option }));
}

describe("Home", () => {
  beforeEach(() => {
    push.mockReset();
    createSession.mockReset().mockResolvedValue({ session: { id: "s9" } });
    chatProject.mockReset().mockResolvedValue({ id: "chat1" });
    projectFiles.mockReset().mockReturnValue({ data: undefined });
    projects = [{ id: "p1", name: "pylib", status: "ready" }];
    useUi.setState({ mode: "build", policy: "auto", homeProject: null });
  });
  afterEach(cleanup);

  it("keeps a composer choice to itself: Settings' defaults stay as set (pages-config-07)", async () => {
    render(<Home />);
    pick("Mode", "Ask");
    pick("Model policy", "Open only");
    expect(screen.getByRole("combobox", { name: "Mode" })).toHaveTextContent("Ask");
    expect(useUi.getState()).toMatchObject({ mode: "build", policy: "auto" });

    const box = screen.getByRole("textbox", { name: "Message" });
    fireEvent.change(box, { target: { value: "Explain how HTTPS works" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await waitFor(() => expect(push).toHaveBeenCalledWith("/s/s9"));
    expect(createSession).toHaveBeenCalledWith(
      expect.objectContaining({ projectId: "chat1", text: "Explain how HTTPS works", mode: "ask", policy: "open_only" }),
    );
    // The next message from Home starts from the defaults again.
    expect(screen.getByRole("combobox", { name: "Mode" })).toHaveTextContent("Build");
    expect(screen.getByRole("combobox", { name: "Model policy" })).toHaveTextContent("Auto");

    // A new default set in Settings is what Home starts with.
    act(() => useUi.getState().setMode("plan"));
    expect(screen.getByRole("combobox", { name: "Mode" })).toHaveTextContent("Plan");
  });

  it("lists the picked project's files for @, and none with no project (ask-chat-03)", () => {
    render(<Home />);
    expect(projectFiles).toHaveBeenLastCalledWith("", false); // ADR 0038: no project by default
    cleanup();

    useUi.setState({ homeProject: "p1" }); // e.g. "Open" on the Projects page
    render(<Home />);
    expect(screen.getByRole("combobox", { name: "Project" })).toHaveTextContent("pylib");
    expect(projectFiles).toHaveBeenLastCalledWith("p1", true);
  });

  it("makes the page inert while the project picker is open (ux-a11y-05)", async () => {
    const { container } = render(<Home />);
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Project" }), { key: "ArrowDown" });
    await screen.findByRole("option", { name: "pylib" });
    await waitFor(() => expect(container).toHaveAttribute("inert"));

    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("option", { name: "pylib" })).toBeNull());
    expect(container).not.toHaveAttribute("inert");
  });

  it("shows a cut-off recent session title in full on hover (ux-a11y-12)", () => {
    render(<Home />);
    expect(screen.getByText(LONG)).toHaveAttribute("title", LONG);
    expect(screen.getByText(/a-project-with-a-rather-long-name/)).toHaveAttribute(
      "title",
      "a-project-with-a-rather-long-name",
    );
  });
});
