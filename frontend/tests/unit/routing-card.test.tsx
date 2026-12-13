import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RoutingCard } from "@/components/models/routing-card";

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
  bindings: { hybrid: { open_executor: ["m1"] } },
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
  models: [{ key: "m1", display_name: "Model one", tier: "open" }],
});

describe("RoutingCard: endpoints disabled on the Models page", () => {
  beforeEach(() => {
    mutate.mockReset();
    routing = base();
  });
  afterEach(cleanup);

  it("does not count a refetched disabled list as an unsaved change", () => {
    const { rerender } = render(<RoutingCard />);
    const confidential = screen.getByRole("switch", { name: "Confidential mode" });
    fireEvent.click(confidential);
    fireEvent.click(confidential); // back to the saved value: the draft exists but equals the server
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    routing = { ...base(), disabled_endpoints: ["nim:m1"] }; // toggled in the Models table, routing refetched
    rerender(<RoutingCard />);
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("saves with the current disabled list, not the one from when editing started", () => {
    const { rerender } = render(<RoutingCard />);
    fireEvent.click(screen.getByRole("switch", { name: "Confidential mode" }));

    routing = { ...base(), disabled_endpoints: ["nim:m1"] };
    rerender(<RoutingCard />);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(mutate).toHaveBeenCalledOnce();
    expect(mutate.mock.calls[0][0]).toMatchObject({ confidential_mode: true, disabled_endpoints: ["nim:m1"] });
  });
});
