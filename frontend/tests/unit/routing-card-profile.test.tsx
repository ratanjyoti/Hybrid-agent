import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RoutingCard } from "@/components/models/routing-card";

// QA findings pages-config-04 (default profile vs. the lists you edit) and pages-config-06 (arrow keys).

const mutate = vi.fn();
let routing: Record<string, unknown>;

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/api/hooks", () => ({
  useRouting: () => ({ isPending: false, isError: false, data: routing }),
  useSaveRouting: () => ({ mutate, isPending: false }),
  useResetRouting: () => ({ mutate: vi.fn(), isPending: false }),
}));

const budget = { max_usd: "1.00", max_steps: 40, max_attempts: 3 };
const base = () => ({
  profile: "hybrid",
  profiles: ["hybrid", "frontier_only", "open_only"],
  roles: ["open_executor"],
  bindings: {
    hybrid: { open_executor: ["m1"] },
    frontier_only: { open_executor: ["m3"] },
    open_only: { open_executor: ["m1", "m2"] },
  },
  defaults: {
    review_sample_rate: 0.2,
    review_diff_lines_over: 300,
    compaction_at: 0.7,
    escalate_context_at: 0.85,
    loop_repeat_threshold: 3,
    no_progress_steps: 8,
    open_budget: budget,
    frontier_budget: budget,
    small_budget: budget,
  },
  confidential_mode: false,
  allow_trial_endpoints: false,
  disabled_endpoints: [] as string[],
  customised: false,
  models: [
    { key: "m1", display_name: "Model one", tier: "open" },
    { key: "m2", display_name: "Nemotron 3.5 Super VL 120B", tier: "open" },
    { key: "m3", display_name: "Frontier model", tier: "frontier" },
  ],
});

const defaultProfile = () => screen.getByRole("radiogroup", { name: "Default profile" });
const save = () => screen.getByRole("button", { name: "Save" });

describe("RoutingCard: default profile and the lists you edit are separate", () => {
  beforeEach(() => {
    mutate.mockReset();
    routing = base();
  });
  afterEach(cleanup);

  it("starts on the default profile's lists, marked as the default", () => {
    render(<RoutingCard />);
    expect(within(defaultProfile()).getByRole("radio", { name: "Hybrid" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("tab", { name: /Hybrid.*default/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Model one")).toBeInTheDocument();
    expect(screen.queryByText("Frontier model")).toBeNull();
  });

  it("looking at another profile's lists does not change the default", () => {
    render(<RoutingCard />);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Open only" }));
    expect(screen.getByRole("tab", { name: "Open only" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Nemotron 3.5 Super VL 120B")).toBeInTheDocument();
    expect(within(defaultProfile()).getByRole("radio", { name: "Hybrid" })).toHaveAttribute("aria-checked", "true");
    expect(save()).toBeDisabled();
  });

  it("saves edits to another profile's list and keeps the default", () => {
    render(<RoutingCard />);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Open only" }));
    fireEvent.click(screen.getByRole("button", { name: "Move Nemotron 3.5 Super VL 120B up" }));
    expect(save()).toBeEnabled();
    fireEvent.click(save());
    expect(mutate).toHaveBeenCalledOnce();
    expect(mutate.mock.calls[0][0]).toMatchObject({
      profile: "hybrid",
      bindings: { open_only: { open_executor: ["m2", "m1"] }, hybrid: { open_executor: ["m1"] } },
    });
  });

  it("the default profile follows the arrow keys and shows its lists", async () => {
    render(<RoutingCard />);
    const hybrid = within(defaultProfile()).getByRole("radio", { name: "Hybrid" });
    hybrid.focus();
    fireEvent.keyDown(hybrid, { key: "ArrowRight" });
    const frontier = within(defaultProfile()).getByRole("radio", { name: "Frontier only" });
    await waitFor(() => expect(frontier).toHaveAttribute("aria-checked", "true"));
    expect(screen.getByRole("tab", { name: /Frontier only.*default/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("Frontier model")).toBeInTheDocument();
    expect(save()).toBeEnabled();
  });

  it("a cut-off model name has a tooltip (QA finding ux-a11y-12)", () => {
    render(<RoutingCard />);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Open only" }));
    expect(screen.getByText("Nemotron 3.5 Super VL 120B")).toHaveAttribute("title", "Nemotron 3.5 Super VL 120B");
  });
});
