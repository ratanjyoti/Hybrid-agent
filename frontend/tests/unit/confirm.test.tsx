import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useConfirm } from "@/components/session/confirm";

function Harness({ second }: { second: () => void }) {
  const [ask, dialog] = useConfirm();
  return (
    <>
      <button
        type="button"
        onClick={() =>
          ask({
            title: "Revert app.py?",
            description: "The file goes back.",
            action: "Revert file",
            // Like doRevert on 409 agent_running: ask again from inside onConfirm.
            onConfirm: async () =>
              ask({ title: "The agent is still working", description: "Revert anyway?", action: "Revert anyway", onConfirm: second }),
          })
        }
      >
        Open
      </button>
      {dialog}
    </>
  );
}

describe("useConfirm", () => {
  afterEach(cleanup);

  it("keeps a follow-up question asked from onConfirm open", async () => {
    const second = vi.fn();
    render(<Harness second={second} />);
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    fireEvent.click(screen.getByRole("button", { name: "Revert file" }));

    await waitFor(() => expect(screen.getByRole("alertdialog")).toHaveTextContent("The agent is still working"));
    fireEvent.click(screen.getByRole("button", { name: "Revert anyway" }));
    await waitFor(() => expect(second).toHaveBeenCalledOnce());
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
  });
});
