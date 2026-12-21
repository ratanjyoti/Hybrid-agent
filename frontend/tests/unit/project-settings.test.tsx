import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectSettings } from "@/components/projects/project-settings";

const mutateAsync = vi.fn();
let settings: Record<string, unknown>;

vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href}>{children}</a>,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/hooks", () => ({
  useProject: () => ({
    isPending: false,
    isError: false,
    data: {
      id: "p1",
      name: "QA pylib",
      default_branch: "main",
      status: "ready",
      settings,
      updated_at: "2026-12-14T10:00:00Z",
    },
  }),
  usePatchProject: () => ({ mutateAsync, isPending: false }),
}));

const DETECTED = {
  setup: ['pip install -e ".[dev]"'],
  build: [],
  lint: ["ruff check --no-fix ."],
  typecheck: [],
  test: ["pytest -q -rA"],
  test_narrow: "pytest -q -rA {target}",
  source: "detected",
};

describe("ProjectSettings: verification commands (ADR 0043)", () => {
  beforeEach(() => {
    mutateAsync.mockReset().mockResolvedValue({});
    settings = { verify_detected: DETECTED };
  });
  afterEach(cleanup);

  it("shows the detected commands in the empty boxes", () => {
    render(<ProjectSettings projectId="p1" />);
    expect(screen.getByLabelText("Setup")).toHaveAttribute("placeholder", 'pip install -e ".[dev]"');
    expect(screen.getByLabelText("Lint")).toHaveAttribute("placeholder", "ruff check --no-fix .");
    expect(screen.getByLabelText("Build")).toHaveAttribute("placeholder", "Nothing detected");
    expect(screen.getByText(/An empty stage uses the detected commands/)).toBeInTheDocument();
  });

  it("a rename sends no empty stages, so the detected commands keep running", async () => {
    render(<ProjectSettings projectId="p1" />);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "QA pylib renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    const body = mutateAsync.mock.calls[0][0];
    expect(body.name).toBe("QA pylib renamed");
    expect(body.verify).toEqual({ test_narrow: null });
  });

  it("sends only the stages that have commands", async () => {
    settings = { verify_detected: DETECTED, verify: { test: ["pytest -x"] } };
    render(<ProjectSettings projectId="p1" />);
    expect(screen.getByLabelText("Tests")).toHaveValue("pytest -x");
    fireEvent.change(screen.getByLabelText("Lint"), { target: { value: "  ruff check .\n\n" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledTimes(1));
    expect(mutateAsync.mock.calls[0][0].verify).toEqual({ lint: ["ruff check ."], test: ["pytest -x"], test_narrow: null });
  });

  it("says so when nothing was detected", () => {
    settings = { verify_detected: { setup: [], build: [], lint: [], typecheck: [], test: [], source: "none" } };
    render(<ProjectSettings projectId="p1" />);
    expect(screen.getByText(/Nothing was detected in this project/)).toBeInTheDocument();
  });

  it("limits the name to what the API accepts", () => {
    render(<ProjectSettings projectId="p1" />);
    expect(screen.getByLabelText("Name")).toHaveAttribute("maxlength", "200");
  });
});
