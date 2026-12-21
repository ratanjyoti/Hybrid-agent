import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { EvalsPage } from "@/components/evals/evals-page";
import { NewRunDialog } from "@/components/evals/new-run-dialog";
import { RunDetail } from "@/components/evals/run-detail";
import { ApiError } from "@/lib/api/client";
import type { EvalEstimateIn, EvalRunDetail } from "@/lib/api/hooks";

/** Evals fixes from the QA pass of 2026-12-14 (pages-config-09, -10, -11, -14). */

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

// Task counts per dataset; a missing dataset answers as the API does.
const DATASETS: Record<string, number> = { "evals/tasks": 10, "evals/small": 3 };
let lastQuery: EvalEstimateIn | undefined;
let run: EvalRunDetail;
let runs: EvalRunDetail[] = [];

vi.mock("@/lib/api/hooks", () => ({
  isEvalActive: (s: string) => ["queued", "running", "cancelling"].includes(s),
  useEvalTasks: (dataset = "evals/tasks") =>
    dataset in DATASETS
      ? { isError: false, data: { dataset, tasks: Array.from({ length: DATASETS[dataset] }, (_, i) => ({ id: `T${i}` })) } }
      : { isError: true, error: new ApiError(400, "invalid_dataset", `No task files at ${dataset}`), data: undefined },
  // A disabled query (no profile) stays pending in TanStack Query: the dialog must not show that as "Estimating...".
  useEvalEstimate: (q: EvalEstimateIn, enabled: boolean) => {
    lastQuery = q;
    if (!enabled || q.profiles.length === 0) return { isPending: true, isError: false, isSuccess: false, data: undefined };
    return {
      isPending: false,
      isError: false,
      isSuccess: true,
      data: {
        llm_mode: "fake",
        tasks: q.limit,
        runs: (q.limit ?? 0) * q.profiles.length * (q.repeats ?? 1),
        estimate_usd: "0.00",
        per_profile_usd: Object.fromEntries(q.profiles.map((p) => [p, "0.00"])),
      },
    };
  },
  useStartEval: () => ({ mutate: vi.fn(), isPending: false }),
  useCancelEval: () => ({ mutate: vi.fn(), isPending: false }),
  useEvalRun: () => ({ isPending: false, isError: false, data: run }),
  useEvalRuns: () => ({ isPending: false, isError: false, data: { items: runs } }),
}));

const metrics = (profile: string, extra: Record<string, unknown> = {}) => ({
  profile,
  tasks: 3,
  resolved: 3,
  resolve_rate: 1,
  cost_usd: 0,
  cost_per_task: 0,
  cost_per_resolved: 0,
  latency_p50_s: 10,
  latency_p90_s: 20,
  escalation_rate: 0,
  frontier_token_share: 0,
  false_pass_rate: 0,
  skipped: 0,
  errors: 0,
  ...extra,
});

function makeRun(over: Partial<EvalRunDetail> = {}): EvalRunDetail {
  return {
    id: "R1",
    name: "Smoke",
    dataset: "/qa/tasks",
    profiles: ["hybrid", "frontier_only"],
    limit: 2,
    repeats: 1,
    status: "failed",
    max_usd: "1",
    estimate_usd: "0.5",
    cost_usd: "0",
    llm_mode: "fake",
    done: 0,
    total: 4,
    created_at: new Date().toISOString(),
    summary: {},
    results: [],
    tasks: [
      { id: "T01", prompt: "Fix add()", difficulty: "easy", tags: [], repo: "r", timeout_s: 300 },
      { id: "T02", prompt: "Fix mul()", difficulty: "easy", tags: [], repo: "r", timeout_s: 300 },
    ],
    ...over,
  };
}

const estimateBox = () => screen.getByTestId("eval-estimate");
const startButton = () => screen.getByRole("button", { name: "Start run" });

describe("New run dialog", () => {
  beforeEach(() => {
    lastQuery = undefined;
  });
  afterEach(cleanup);

  it("asks for a profile instead of estimating forever when none is ticked", () => {
    render(<NewRunDialog open onOpenChange={vi.fn()} />);
    expect(estimateBox()).toHaveTextContent("20 task runs");
    fireEvent.click(screen.getByRole("checkbox", { name: /Hybrid/ }));
    fireEvent.click(screen.getByRole("checkbox", { name: /Frontier only/ }));
    expect(estimateBox()).toHaveTextContent("Pick at least one profile to see the estimate.");
    expect(estimateBox()).not.toHaveTextContent("Estimating");
    expect(startButton()).toBeDisabled();
  });

  it("flags tasks and repeats out of range, then shows the value that will be used", () => {
    render(<NewRunDialog open onOpenChange={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("Cost cap (USD)"), { target: { value: "5" } });
    expect(startButton()).toBeEnabled();

    const tasks = screen.getByLabelText("Tasks");
    fireEvent.change(tasks, { target: { value: "999" } });
    expect(tasks).toHaveAttribute("aria-invalid", "true");
    expect(tasks).toHaveAccessibleDescription("Use 1 to 10.");
    expect(startButton()).toBeDisabled();
    expect(lastQuery?.limit).toBe(10);
    fireEvent.blur(tasks);
    expect(tasks).toHaveValue(10);
    expect(tasks).toHaveAttribute("aria-invalid", "false");
    expect(startButton()).toBeEnabled();

    fireEvent.change(tasks, { target: { value: "0" } });
    fireEvent.blur(tasks);
    expect(tasks).toHaveValue(1);

    const repeats = screen.getByLabelText("Repeats");
    fireEvent.change(repeats, { target: { value: "50" } });
    expect(repeats).toHaveAccessibleDescription("Use 1 to 10.");
    expect(startButton()).toBeDisabled();
    fireEvent.blur(repeats);
    expect(repeats).toHaveValue(10);
    expect(estimateBox()).toHaveTextContent("20 task runs"); // 1 task x 2 profiles x 10 repeats
    expect(startButton()).toBeEnabled();
  });

  it("lets the owner pick a dataset; the task count follows it", () => {
    render(<NewRunDialog open onOpenChange={vi.fn()} />);
    const dataset = screen.getByLabelText("Dataset");
    expect(dataset).toHaveValue("evals/tasks");
    expect(screen.getByTestId("eval-dataset-help")).toHaveTextContent("10 tasks");
    expect(screen.getByLabelText("Tasks")).toHaveValue(10);

    fireEvent.change(dataset, { target: { value: "evals/small" } });
    expect(lastQuery?.dataset).toBe("evals/tasks"); // applied when the field is left, not on every key
    fireEvent.blur(dataset);
    expect(lastQuery).toMatchObject({ dataset: "evals/small", limit: 3 });
    expect(screen.getByLabelText("Tasks")).toHaveValue(3);
    expect(screen.getByTestId("eval-dataset-help")).toHaveTextContent("3 tasks");

    fireEvent.change(dataset, { target: { value: "evals/nope" } });
    fireEvent.keyDown(dataset, { key: "Enter" });
    expect(dataset).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("eval-dataset-help")).toHaveTextContent("No task files at evals/nope");
    fireEvent.change(screen.getByLabelText("Cost cap (USD)"), { target: { value: "5" } });
    expect(startButton()).toBeDisabled();
  });
});

describe("Run detail", () => {
  afterEach(cleanup);

  it("shows a failed run's reason and its items as not run", () => {
    run = makeRun({ summary: { error: "The run stopped before it finished: the worker restarted while it was going." } });
    render(<RunDetail runId="R1" />);
    expect(screen.getByRole("alert")).toHaveTextContent("the worker restarted while it was going");
    const cells = within(screen.getByTestId("eval-matrix")).getAllByTestId("eval-cell");
    expect(cells).toHaveLength(4);
    cells.forEach((c) => expect(c).toHaveTextContent("Not run"));
    expect(screen.queryByText("waiting")).toBeNull();
  });

  it("still says waiting while the run is going", () => {
    run = makeRun({ status: "running" });
    render(<RunDetail runId="R1" />);
    expect(screen.getAllByText("waiting")).toHaveLength(4);
    expect(screen.queryByText("Not run")).toBeNull();
  });

  it("gives each profile's resolve rate a 95 % CI", () => {
    run = makeRun({
      status: "done",
      summary: {
        // frontier_only was summarised before the interval existed.
        metrics: { hybrid: metrics("hybrid", { resolve_rate_ci: [0.4385, 1] }), frontier_only: metrics("frontier_only") },
        comparisons: [],
      },
    });
    render(<RunDetail runId="R1" />);
    const row = screen.getByRole("rowheader", { name: /Resolve rate, 95 % CI/ }).closest("tr")!;
    const cells = within(row).getAllByRole("cell");
    expect(cells.map((c) => c.textContent)).toEqual(["44 % to 100 %", "-"]);
  });
});

describe("Runs table", () => {
  afterEach(cleanup);

  it("has a dataset column", () => {
    runs = [makeRun({ status: "done", dataset: "/qa/tasks", done: 4, total: 4 })];
    render(<EvalsPage />);
    const table = screen.getByTestId("eval-runs");
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "Run",
      "Dataset",
      "Status",
      "Progress",
      "Resolved",
      "Cost",
      "Started",
    ]);
    const row = within(table).getByTestId("eval-run-row");
    expect(row).toHaveTextContent("/qa/tasks");
    expect(row).toHaveTextContent("4 / 4");
  });
});
