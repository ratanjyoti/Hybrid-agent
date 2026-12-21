import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { BudgetDialog } from "@/components/session/budget-dialog";
import { applyEvent, emptyTranscript, type TranscriptState } from "@/lib/transcript/reducer";

vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href}>{children}</a>,
}));

let isAdmin = true;
vi.mock("@/lib/api/hooks", () => ({ useIsAdmin: () => isAdmin }));

const budgetError = (seq: number, budget: string) =>
  ({
    seq,
    type: "error",
    payload: { code: "budget_reached", budget, limit_usd: "2.00", spent_usd: "2.0131", message: "Task budget reached" },
  }) as const;

const withEvents = (base: TranscriptState, ...events: { seq: number; type: string; payload: Record<string, unknown> }[]) =>
  events.reduce(applyEvent, base);

describe("BudgetDialog (plan 7.7, scenario 7)", () => {
  afterEach(() => {
    cleanup();
    isAdmin = true;
  });

  it("tells people who signed up what they can do, not to edit .env (ADR 0047)", () => {
    isAdmin = false;
    const own = withEvents(emptyTranscript(), budgetError(2, "user"));
    const { rerender } = render(<BudgetDialog state={own} since={1} />);
    expect(screen.getByTestId("budget-dialog")).toHaveTextContent("The monthly budget is reached");
    expect(screen.getByTestId("budget-dialog")).toHaveTextContent("your account's limit");
    for (const [i, budget] of ["run", "task", "session", "month"].entries()) {
      act(() => rerender(<BudgetDialog state={withEvents(own, budgetError(3 + i, budget))} since={1} />));
      expect(screen.getByTestId("budget-dialog").textContent).not.toMatch(/\.env|_USD|Models/);
    }
  });

  it("does not open for a budget error replayed from history", () => {
    const state = withEvents(emptyTranscript(), budgetError(5, "task"));
    const { rerender } = render(<BudgetDialog state={state} since={null} />);
    expect(screen.queryByTestId("budget-dialog")).toBeNull();
    act(() => rerender(<BudgetDialog state={state} since={5} />));
    expect(screen.queryByTestId("budget-dialog")).toBeNull();
  });

  it("does not open when the replay is applied after the page counts as loaded", () => {
    // The transcript shows once the first chunk arrives, but events are applied a frame later and the replay can
    // span many chunks: the baseline is the session's last seq at page load, not what the state holds then.
    const { rerender } = render(<BudgetDialog state={emptyTranscript()} since={7} />);
    act(() =>
      rerender(
        <BudgetDialog
          state={withEvents(emptyTranscript(), { seq: 1, type: "session.status", payload: { status: "running" } }, budgetError(5, "task"))}
          since={7}
        />,
      ),
    );
    expect(screen.queryByTestId("budget-dialog")).toBeNull();
  });

  it("opens for a new budget error, names the budget, the spend and where to raise it", () => {
    const loaded = withEvents(emptyTranscript(), { seq: 1, type: "session.status", payload: { status: "running" } });
    const { rerender } = render(<BudgetDialog state={loaded} since={1} />);
    expect(screen.queryByTestId("budget-dialog")).toBeNull();

    act(() => rerender(<BudgetDialog state={withEvents(loaded, budgetError(2, "task"))} since={1} />));
    const dialog = screen.getByTestId("budget-dialog");
    expect(dialog).toHaveTextContent("The task budget is reached");
    expect(dialog).toHaveTextContent("Spent $2.0131 of the $2.00 task budget");
    expect(dialog).toHaveTextContent("TASK_BUDGET_USD");
    expect(screen.getByRole("link", { name: "Open Usage" })).toHaveAttribute("href", "/usage");

    fireEvent.click(screen.getByRole("button", { name: "OK" }));
    expect(screen.queryByTestId("budget-dialog")).toBeNull();
  });

  it("points a run budget to the Models page", () => {
    const loaded = emptyTranscript();
    const { rerender } = render(<BudgetDialog state={loaded} since={0} />);
    act(() => rerender(<BudgetDialog state={withEvents(loaded, budgetError(3, "run"))} since={0} />));
    expect(screen.getByRole("link", { name: "Open Models" })).toHaveAttribute("href", "/models");
  });
});
