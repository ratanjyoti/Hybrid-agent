import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it } from "vitest";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";

// QA finding ux-a11y-01: dialogs opened from state (no Radix Trigger) gave focus to <body> on close.

function DialogHarness({ onCloseAutoFocus }: { onCloseAutoFocus?: (e: Event) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <main id="main" tabIndex={-1}>
      <button type="button">Before</button>
      <button type="button" onClick={() => setOpen(true)}>
        New project
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent onCloseAutoFocus={onCloseAutoFocus}>
          <DialogTitle>New project</DialogTitle>
          <DialogDescription>Pick a source.</DialogDescription>
          <input aria-label="Name" />
        </DialogContent>
      </Dialog>
    </main>
  );
}

/** A row that deletes itself from its confirm dialog, like the sidebar's trash button. */
function DeleteHarness() {
  const [rows, setRows] = useState(["s1"]);
  const [ask, setAsk] = useState<string | null>(null);
  return (
    <main id="main" tabIndex={-1}>
      {rows.map((r) => (
        <button key={r} type="button" onClick={() => setAsk(r)}>
          Delete {r}
        </button>
      ))}
      <AlertDialog open={ask !== null} onOpenChange={(o) => !o && setAsk(null)}>
        <AlertDialogContent>
          <AlertDialogTitle>Delete session?</AlertDialogTitle>
          <AlertDialogDescription>This cannot be undone.</AlertDialogDescription>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction onClick={() => setRows((rs) => rs.filter((x) => x !== ask))}>Delete</AlertDialogAction>
        </AlertDialogContent>
      </AlertDialog>
    </main>
  );
}

function SheetHarness() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Open navigation
      </button>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side="left">
          <SheetTitle>Navigation</SheetTitle>
          <SheetDescription>Pages and sessions.</SheetDescription>
          <a href="#projects">Projects</a>
        </SheetContent>
      </Sheet>
    </>
  );
}

const open = (name: string) => {
  const opener = screen.getByRole("button", { name });
  opener.focus();
  fireEvent.click(opener);
  return opener;
};

describe("focus returns to the opener when a dialog closes", () => {
  afterEach(cleanup);

  it("Dialog: Esc gives focus back to the button that opened it", async () => {
    render(<DialogHarness />);
    const opener = open("New project");
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));

    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("Dialog: the close button gives focus back too", async () => {
    render(<DialogHarness />);
    const opener = open("New project");
    fireEvent.click(await screen.findByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("Dialog: a caller that handles focus itself keeps control", async () => {
    const before = () => screen.getByRole("button", { name: "Before" });
    render(
      <DialogHarness
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          before().focus();
        }}
      />,
    );
    open("New project");
    await screen.findByRole("dialog");
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(before()).toHaveFocus());
  });

  it("AlertDialog: Cancel gives focus back to the row's button", async () => {
    render(<DeleteHarness />);
    const opener = open("Delete s1");
    await screen.findByRole("alertdialog");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    await waitFor(() => expect(opener).toHaveFocus());
  });

  it("AlertDialog: when the opener is gone, focus goes to the main area, not <body>", async () => {
    render(<DeleteHarness />);
    open("Delete s1");
    await screen.findByRole("alertdialog");
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(screen.queryByRole("button", { name: "Delete s1" })).toBeNull();
    await waitFor(() => expect(screen.getByRole("main")).toHaveFocus());
  });

  it("Sheet: Esc gives focus back to the menu button", async () => {
    render(<SheetHarness />);
    const opener = open("Open navigation");
    await screen.findByRole("dialog");
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(opener).toHaveFocus());
  });
});
