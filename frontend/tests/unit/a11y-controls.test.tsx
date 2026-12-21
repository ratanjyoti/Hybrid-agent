import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ScrollBox } from "@/components/session/items";
import { buttonVariants } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Segmented, SegmentedItem } from "@/components/ui/segmented";

afterEach(cleanup);

describe("Segmented (QA finding pages-config-06)", () => {
  function Period() {
    const [v, setV] = useState("30d");
    return (
      <Segmented aria-label="Period" value={v} onValueChange={setV}>
        <SegmentedItem value="7d">7 days</SegmentedItem>
        <SegmentedItem value="30d">30 days</SegmentedItem>
        <SegmentedItem value="custom">Custom</SegmentedItem>
      </Segmented>
    );
  }

  it("is one Tab stop, and Tab lands on the checked radio", async () => {
    render(<Period />);
    // Radix makes the group the single Tab stop and hands its focus to the checked radio.
    const group = screen.getByRole("radiogroup", { name: "Period" });
    expect(group).toHaveAttribute("tabindex", "0");
    for (const radio of screen.getAllByRole("radio")) expect(radio).toHaveAttribute("tabindex", "-1");
    group.focus();
    await waitFor(() => expect(screen.getByRole("radio", { name: "30 days" })).toHaveFocus());
  });

  it("arrow keys move the focus and the choice", async () => {
    render(<Period />);
    const thirty = screen.getByRole("radio", { name: "30 days" });
    thirty.focus();
    fireEvent.keyDown(thirty, { key: "ArrowRight" });
    const custom = screen.getByRole("radio", { name: "Custom" });
    await waitFor(() => expect(custom).toHaveFocus());
    await waitFor(() => expect(custom).toHaveAttribute("aria-checked", "true"));
    expect(thirty).toHaveAttribute("aria-checked", "false");

    fireEvent.keyDown(custom, { key: "ArrowLeft" });
    await waitFor(() => expect(thirty).toHaveAttribute("aria-checked", "true"));
  });
});

describe("DropdownMenu (QA finding ux-a11y-05)", () => {
  it("does not hide the page with aria-hidden while open", async () => {
    const onSelect = vi.fn();
    render(
      <div data-testid="shell">
        <a href="#main">Skip to content</a>
        <DropdownMenu>
          <DropdownMenuTrigger>Session actions</DropdownMenuTrigger>
          <DropdownMenuContent>
            <DropdownMenuItem onSelect={onSelect}>Rename</DropdownMenuItem>
            <DropdownMenuItem variant="destructive">Delete</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>,
    );
    const trigger = screen.getByRole("button", { name: "Session actions" });
    trigger.focus();
    fireEvent.keyDown(trigger, { key: "Enter" });
    const menu = await screen.findByRole("menu");
    expect(screen.getByTestId("shell")).not.toHaveAttribute("aria-hidden");
    // Destructive items use the danger text colour, not the tomato 9 fill (QA finding ux-a11y-02).
    const del = screen.getByRole("menuitem", { name: "Delete" });
    expect(del.className).toContain("data-[variant=destructive]:text-danger-text");
    expect(del.className).not.toMatch(/text-destructive(\s|$)/);

    fireEvent.keyDown(menu, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
    await waitFor(() => expect(trigger).toHaveFocus());
  });
});

describe("Button classes", () => {
  it("destructive text uses --danger-text and keeps the soft fill (QA finding ux-a11y-02)", () => {
    const cls = buttonVariants({ variant: "destructive" });
    expect(cls).toContain("text-danger-text");
    expect(cls).toContain("bg-destructive/10");
    expect(cls).not.toMatch(/(^|\s)text-destructive(\s|$)/);
  });

  it("keeps the plan's focus outline: no outline-none and no faint 50 % ring (QA finding ux-a11y-06)", () => {
    for (const variant of ["default", "outline", "ghost", "destructive"] as const) {
      const cls = buttonVariants({ variant });
      expect(cls).not.toMatch(/(^|\s)outline-none(\s|$)/);
      expect(cls).not.toContain("ring-ring/50");
    }
  });

  it("is 40 px on phones in every size (QA finding ux-a11y-08)", () => {
    for (const size of ["default", "xs", "sm", "lg"] as const) expect(buttonVariants({ size })).toContain("max-[899px]:h-10");
    for (const size of ["icon", "icon-xs", "icon-sm", "icon-lg"] as const)
      expect(buttonVariants({ size })).toContain("max-[899px]:size-10");
  });
});

describe("ScrollBox (QA finding ux-a11y-04)", () => {
  // jsdom has no ResizeObserver; this one reports once when it starts, as browsers do.
  beforeEach(() => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(private cb: () => void) {}
        observe() {
          this.cb();
        }
        disconnect() {}
        unobserve() {}
      },
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("short output adds no Tab stop", () => {
    render(
      <ScrollBox label="Output of pytest -q" content="ok" className="max-h-80 overflow-auto">
        ok
      </ScrollBox>,
    );
    expect(screen.queryByRole("region")).toBeNull();
    expect(screen.getByText("ok")).not.toHaveAttribute("tabindex");
  });

  it("output that scrolls becomes a named region the keyboard can reach", async () => {
    const spy = vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(900);
    const spy2 = vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(320);
    try {
      render(
        <ScrollBox label="Output of pytest -q" content="many lines" className="max-h-80 overflow-auto">
          many lines
        </ScrollBox>,
      );
      const region = await screen.findByRole("region", { name: "Output of pytest -q" });
      expect(region).toHaveAttribute("tabindex", "0");
    } finally {
      spy.mockRestore();
      spy2.mockRestore();
    }
  });
});
