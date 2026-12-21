import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { NewProjectDialog } from "@/components/projects/new-project-dialog";
import { ProjectsPage } from "@/components/projects/projects-page";
import { ApiError } from "@/lib/api/client";

const retryMutate = vi.fn();
let projects: Record<string, unknown>[];

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/hooks", () => ({
  useProjects: () => ({ isPending: false, data: { items: projects } }),
  useRetryImport: () => ({ mutate: retryMutate, isPending: false }),
  useDeleteProject: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCreateProject: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUploadProject: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

const project = (id: string, name: string, extra: Record<string, unknown> = {}) => ({
  id,
  name,
  source_type: "git",
  default_branch: "main",
  status: "ready",
  error: null,
  settings: {},
  updated_at: new Date().toISOString(),
  ...extra,
});

describe("ProjectsPage: failed imports", () => {
  beforeEach(() => {
    retryMutate.mockReset();
    vi.mocked(toast.error).mockReset();
    projects = [
      project("z1", "QA zip", { source_type: "zip", status: "failed", error: "unzip_failed: Not a valid zip file" }),
      project("g1", "QA repo", { status: "failed", error: "clone_failed: The repository was not found" }),
    ];
  });
  afterEach(cleanup);

  it("a failed zip import offers a new upload instead of a Retry that cannot work", () => {
    render(<ProjectsPage />);
    const row = screen.getAllByRole("row").find((r) => r.textContent?.includes("QA zip"))!;
    expect(within(row).queryByRole("button", { name: /Retry/ })).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: "Upload the zip again" }));

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("tab", { name: "Folder or zip" })).toHaveAttribute("aria-selected", "true");
    expect(within(dialog).getByLabelText("Name (optional)")).toHaveValue("QA zip");
    // The failed project's own name is not reported as a duplicate.
    expect(within(dialog).queryByText(/already exists/)).toBeNull();
  });

  it("a refused retry shows why", () => {
    retryMutate.mockImplementation((_id: string, opts: { onError: (e: unknown) => void }) =>
      opts.onError(new ApiError(400, "not_failed", "Only a failed import can be retried")),
    );
    render(<ProjectsPage />);
    const row = screen.getAllByRole("row").find((r) => r.textContent?.includes("QA repo"))!;
    fireEvent.click(within(row).getByRole("button", { name: /Retry/ }));
    expect(retryMutate).toHaveBeenCalledWith("g1", expect.anything());
    expect(toast.error).toHaveBeenCalledWith("Only a failed import can be retried");
  });

  it("keeps the short columns on one line and clamps a long error", () => {
    render(<ProjectsPage />);
    expect(screen.getByRole("columnheader", { name: "Last activity" })).toHaveClass("whitespace-nowrap");
    const error = screen.getAllByText(/clone_failed/)[0];
    expect(error).toHaveClass("line-clamp-2");
    expect(error).toHaveAttribute("title", "clone_failed: The repository was not found");
  });

  it("an unnamed project still has a label", () => {
    projects = [project("e1", "")];
    render(<ProjectsPage />);
    expect(screen.getAllByRole("button", { name: "Actions for Unnamed project" }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: "Unnamed project" }).length).toBeGreaterThan(0);
  });
});

describe("NewProjectDialog", () => {
  beforeEach(() => {
    projects = [project("p1", "todo-api"), project("z1", "QA zip", { status: "failed" })];
  });
  afterEach(cleanup);

  it("warns, without blocking, when the name is already used", () => {
    render(<NewProjectDialog open onOpenChange={() => {}} />);
    const name = screen.getByLabelText("Name");
    expect(name).toHaveAttribute("maxlength", "200");
    fireEvent.change(name, { target: { value: " Todo-API " } });
    expect(screen.getByText("A project with this name already exists.")).toBeInTheDocument();
    expect(name).toHaveAttribute("aria-describedby", "np-name-taken");
    expect(screen.getByRole("button", { name: "Create project" })).toBeEnabled();
    fireEvent.change(name, { target: { value: "todo-api-2" } });
    expect(screen.queryByText("A project with this name already exists.")).toBeNull();
  });

  it("checks the name a Git import gets from its URL", () => {
    render(<NewProjectDialog open onOpenChange={() => {}} initialSource="git" />);
    fireEvent.change(screen.getByLabelText("Repository URL"), { target: { value: "https://github.com/acme/todo-api.git" } });
    expect(screen.getByText("A project with this name already exists.")).toBeInTheDocument();
  });

  it("shows a focus ring on the zip drop zone and fits the tabs on narrow phones", () => {
    render(<NewProjectDialog open onOpenChange={() => {}} initialSource="zip" />);
    const zip = document.querySelector('label[for="np-zip"]');
    expect(zip?.className).toContain("has-[:focus-visible]:outline-2");
    for (const tab of screen.getAllByRole("tab")) {
      expect(tab.querySelector("svg")).toHaveClass("max-[400px]:hidden");
    }
  });
});
