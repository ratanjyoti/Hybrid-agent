import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DECIDE_YOURSELF, QuestionCard } from "@/components/session/question-card";
import { isBusy, waitsForAnswer } from "@/lib/transcript/busy";
import type { Item, NoteItem } from "@/lib/transcript/reducer";

const decide = vi.fn();

vi.mock("@/lib/api/hooks", () => ({
  useDecideApproval: () => ({ mutateAsync: decide, isPending: false }),
}));

function card(kind: "clarify" | "question", status = "pending", payload: Record<string, unknown> = {}): NoteItem {
  const base =
    kind === "clarify"
      ? { questions: ["Which part is slow: the orders list or the search?", "How fast should it be?"], summary: "Speed up the app" }
      : { question: "Should add() also accept strings?", task_id: "t1" };
  return { kind: "approval", key: "approval:a1", seq: 1, id: "a1", data: { kind, status, payload: { ...base, ...payload } } };
}

describe("QuestionCard (ADR 0053)", () => {
  // A block body: a function returned from beforeEach is run as the test's teardown.
  beforeEach(() => {
    decide.mockReset().mockResolvedValue({});
  });
  afterEach(cleanup);

  it("sends the answer to a question asked before the work as a message", async () => {
    const onAnswer = vi.fn().mockResolvedValue(undefined);
    render(<QuestionCard note={card("clarify")} onAnswer={onAnswer} />);
    expect(screen.getByRole("group", { name: "The agent has questions before it starts" })).toBeTruthy();
    expect(screen.getByText("How fast should it be?")).toBeTruthy();
    const send = screen.getByRole("button", { name: "Send answer" }) as HTMLButtonElement;
    expect(send.disabled).toBe(true); // nothing typed yet
    fireEvent.change(screen.getByRole("textbox", { name: "Your answer" }), { target: { value: " The orders list " } });
    fireEvent.click(send);
    await waitFor(() => expect(onAnswer).toHaveBeenCalledWith("The orders list"));
    expect(decide).not.toHaveBeenCalled(); // never through the approvals endpoint
  });

  it("lets the agent decide before the work with a message that says so", async () => {
    const onAnswer = vi.fn().mockResolvedValue(undefined);
    render(<QuestionCard note={card("clarify")} onAnswer={onAnswer} />);
    fireEvent.click(screen.getByRole("button", { name: "Let the agent decide" }));
    await waitFor(() => expect(onAnswer).toHaveBeenCalledWith(DECIDE_YOURSELF));
  });

  it("answers a question during the work through the approval, Ctrl+Enter sends", async () => {
    render(<QuestionCard note={card("question")} />);
    expect(screen.getByText("Should add() also accept strings?")).toBeTruthy();
    const box = screen.getByRole("textbox", { name: "Your answer" });
    fireEvent.change(box, { target: { value: "Numbers only" } });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    await waitFor(() =>
      expect(decide).toHaveBeenCalledWith({ id: "a1", decision: "allow", scope: "once", answer: "Numbers only" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Let the agent decide" }));
    await waitFor(() => expect(decide).toHaveBeenLastCalledWith({ id: "a1", decision: "deny", scope: "once" }));
  });

  it("shows the outcome once decided", () => {
    const { rerender } = render(<QuestionCard note={card("question", "allowed", { answer: "Numbers only" })} />);
    expect(screen.getByText("You answered: Numbers only")).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
    rerender(<QuestionCard note={card("question", "denied")} />);
    expect(screen.getByText("Left to the agent.")).toBeTruthy();
    rerender(<QuestionCard note={card("clarify", "expired")} />);
    expect(screen.getByText("Withdrawn: the session was stopped.")).toBeTruthy();
  });

  it("shows the error and keeps the answer when sending fails", async () => {
    decide.mockImplementation(async () => {
      throw new Error("This request was already allowed");
    });
    render(<QuestionCard note={card("question")} />);
    const box = screen.getByRole("textbox", { name: "Your answer" }) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "Numbers only" } });
    fireEvent.click(screen.getByRole("button", { name: "Send answer" }));
    await waitFor(() => expect(screen.getByText("This request was already allowed")).toBeTruthy());
    expect(box.value).toBe("Numbers only");
  });
});

describe("busy (ADR 0053)", () => {
  const items = (status: string, kind = "clarify"): Item[] => [card(kind as "clarify", status)];

  it("leaves the composer free while a question asked before the work waits", () => {
    expect(waitsForAnswer(items("pending"))).toBe(true);
    expect(isBusy("waiting_approval", items("pending"))).toBe(false);
    expect(isBusy("waiting_approval", items("allowed"))).toBe(true);
    expect(isBusy("waiting_approval", items("pending", "question"))).toBe(true); // a run is waiting
    expect(isBusy("waiting_approval", [])).toBe(true);
    expect(isBusy("running", items("pending"))).toBe(true);
    expect(isBusy("idle", [])).toBe(false);
  });
});
