import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { BudgetDialog } from "@/components/session/budget-dialog";
import { applyEvent, emptyTranscript, type TranscriptState } from "@/lib/transcript/reducer";

vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => <a href={href}>{children}</a>,
}));

const budgetError = (seq: number, budget: string) =>
  ({
    seq,
    type: "error",
    payload: { code: "budget_reached", budget, limit_usd: "2.00", spent_usd: "2.0131", message: "Task budget reached" },
  }) as const;

const withEvents = (base: TranscriptState, ...events: { seq: number; type: string; payload: Record<string, unknown> }[]) =>
  events.reduce(applyEvent, base);

describe("BudgetDialog (plan 7.7, scenario 7)", () => {
  it("does not open for a budget error replayed from history", () => {
    const state = withEvents(emptyTranscript(), budgetError(5, "task"));
    render(<BudgetDialog state={state} loaded />);
    expect(screen.queryByTestId("budget-dialog")).toBeNull();
  });

  it("opens for a new budget error, names the budget, the spend and where to raise it", () => {
    const loaded = withEvents(emptyTranscript(), { seq: 1, type: "session.status", payload: { status: "running" } });
    const { rerender } = render(<BudgetDialog state={loaded} loaded />);
    expect(screen.queryByTestId("budget-dialog")).toBeNull();

    act(() => rerender(<BudgetDialog state={withEvents(loaded, budgetError(2, "task"))} loaded />));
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
    const { rerender } = render(<BudgetDialog state={loaded} loaded />);
    act(() => rerender(<BudgetDialog state={withEvents(loaded, budgetError(3, "run"))} loaded />));
    expect(screen.getByRole("link", { name: "Open Models" })).toHaveAttribute("href", "/models");
  });
});
