import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PlanCard } from "@/components/session/plan-card";
import type { NoteItem } from "@/lib/transcript/reducer";

const approve = vi.fn();

vi.mock("@/lib/api/hooks", () => ({
  useApprovePlan: () => ({ mutateAsync: approve, isPending: false }),
  useRejectPlan: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

const note: NoteItem = {
  kind: "plan",
  key: "plan:p1",
  seq: 1,
  id: "p1",
  data: {
    plan_id: "p1",
    title: "Greeter",
    status: "draft",
    tasks: [{ id: "t1", title: "Add greet", acceptance: [{ kind: "test", value: "pytest -q" }] }],
  },
};

describe("PlanCard: editing acceptance checks", () => {
  beforeEach(() => approve.mockReset().mockResolvedValue({}));
  afterEach(cleanup);

  it("keeps the text as typed and parses it only on approve", async () => {
    render(<PlanCard note={note} sessionId="s1" />);
    fireEvent.click(screen.getByRole("button", { name: "Edit tasks" }));
    const box = screen.getByRole("textbox", { name: /Task 1 acceptance criteria/ }) as HTMLTextAreaElement;
    expect(box.value).toBe("pytest -q");

    // A new line and a trailing space survive typing.
    fireEvent.change(box, { target: { value: "pytest -q\n" } });
    expect(box.value).toBe("pytest -q\n");
    fireEvent.change(box, { target: { value: "pytest -q\nruff check \n\n" } });
    expect(box.value).toBe("pytest -q\nruff check \n\n");

    fireEvent.click(screen.getByRole("button", { name: "Approve and build" }));
    await waitFor(() => expect(approve).toHaveBeenCalledOnce());
    const { tasks } = approve.mock.calls[0][0];
    expect(tasks[0].acceptance).toEqual([
      { kind: "test", value: "pytest -q" },
      { kind: "command", value: "ruff check" },
    ]);
  });

  it("approves the plan as proposed when nothing was edited", async () => {
    render(<PlanCard note={note} sessionId="s1" />);
    fireEvent.click(screen.getByRole("button", { name: "Approve and build" }));
    await waitFor(() => expect(approve).toHaveBeenCalledWith({ planId: "p1", tasks: undefined }));
  });
});
