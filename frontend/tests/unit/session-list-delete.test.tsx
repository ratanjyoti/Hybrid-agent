import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SessionList } from "@/components/shell/session-list";

const mutateAsync = vi.fn();
const push = vi.fn();
let activeId: string | undefined;
let noProject: { id: string; name: string } | null = null;
let projects: { id: string; name: string }[] = [{ id: "p1", name: "todo-api" }];

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({
  useParams: () => ({ sessionId: activeId }),
  useRouter: () => ({ push }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const session = (id: string, title: string) => ({
  id,
  title,
  status: "idle",
  last_seq: 3,
  updated_at: new Date().toISOString(),
});

vi.mock("@/lib/api/hooks", () => ({
  useProjects: () => ({ isPending: false, data: { items: projects } }),
  useNoProject: () => ({ data: noProject }),
  useProjectSessions: () => ({
    isPending: false,
    isSuccess: true,
    hasNextPage: false,
    data: { pages: [{ items: [session("s1", "Add pagination"), session("s2", "Fix the CSV export")] }] },
  }),
  useSearchSessions: () => ({ isPending: false, data: { items: [] } }),
  useDeleteSession: () => ({ mutateAsync, isPending: false }),
}));

describe("SessionList: delete a past session", () => {
  beforeEach(() => {
    mutateAsync.mockReset().mockResolvedValue(undefined);
    push.mockReset();
    activeId = undefined;
    noProject = null;
    projects = [{ id: "p1", name: "todo-api" }];
  });
  afterEach(cleanup);

  it("asks first, then deletes the chosen session and stays on the page", async () => {
    render(<SessionList query="" />);
    fireEvent.click(screen.getByRole("button", { name: "Delete session Fix the CSV export" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Delete “Fix the CSV export”?");
    expect(mutateAsync).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Delete session" }));
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledWith("s2"));
    expect(push).not.toHaveBeenCalled();
  });

  it("leaves the session page when the open session is deleted", async () => {
    activeId = "s1";
    render(<SessionList query="" />);
    fireEvent.click(screen.getByRole("button", { name: "Delete session Add pagination" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete session" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/"));
  });

  it("cancel deletes nothing", () => {
    render(<SessionList query="" />);
    fireEvent.click(screen.getByRole("button", { name: "Delete session Add pagination" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(mutateAsync).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("lists sessions with no project in their own group first (ADR 0038)", () => {
    noProject = { id: "chat", name: "No project" };
    render(<SessionList query="" />);
    const groups = screen.getAllByRole("button", { expanded: true }).map((b) => b.textContent);
    expect(groups).toEqual(["No project", "todo-api"]);
  });

  it("shows the no-project group even when there are no projects", () => {
    noProject = { id: "chat", name: "No project" };
    projects = [];
    render(<SessionList query="" />);
    expect(screen.getByRole("button", { name: "No project" })).toBeInTheDocument();
    expect(screen.queryByText(/No sessions yet/)).toBeNull();
  });
});
