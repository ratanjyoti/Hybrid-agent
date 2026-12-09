import { expect, test, type Locator, type Page } from "@playwright/test";

import { QUICK_EDIT, uniqueName } from "./helpers";

/** Press Tab until `target` has focus (fails after `max` presses). Proves the control is reachable by keyboard. */
async function tabTo(page: Page, target: Locator, max = 250) {
  for (let i = 0; i < max; i++) {
    if (await target.evaluate((el) => el === document.activeElement || el.contains(document.activeElement)).catch(() => false)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error(`Could not reach ${target} with Tab`);
}

/** M6 acceptance: the quick-edit flow without the mouse. */
test("keyboard only: create a project, run the agent, review, revert and undo", async ({ page }) => {
  const name = uniqueName("Hello API by keyboard");

  await page.goto("/projects");
  // Skip the sidebar (it grows with every session) the way a keyboard user would.
  await tabTo(page, page.getByRole("link", { name: "Skip to content" }));
  await page.keyboard.press("Enter");
  await tabTo(page, page.getByRole("main").getByRole("button", { name: "New project" }).first());
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "New project" });
  await expect(dialog).toBeVisible();
  await tabTo(page, dialog.getByRole("tab", { selected: true }));
  await page.keyboard.press("End"); // last tab: Empty
  await expect(dialog.getByRole("tab", { name: "Empty" })).toHaveAttribute("aria-selected", "true");
  await tabTo(page, dialog.getByRole("radio", { name: /FastAPI service/ }));
  await page.keyboard.press("Space");
  await tabTo(page, dialog.getByLabel("Name"));
  await page.keyboard.type(name);
  await page.keyboard.press("Enter");
  await expect(dialog).toBeHidden();
  const row = page.getByRole("row").filter({ hasText: name });
  await expect(row.getByText("Importing...")).toBeHidden({ timeout: 60_000 });

  await page.goto("/");
  await expect(page.getByRole("combobox", { name: "Project" })).toContainText(name);
  await expect(page.getByRole("textbox", { name: "Message" })).toBeFocused();
  await page.keyboard.type(QUICK_EDIT);
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/s\/[0-9A-Z]+$/);
  await expect(page.getByTestId("summary-card")).toBeVisible({ timeout: 180_000 });
  await expect(page.getByTestId("command-card").first()).toHaveAttribute("data-status", "success");

  // Keyboard shortcut for the panel, then Ctrl+1 for Changes.
  await page.keyboard.press("Control+j");
  const panel = page.getByRole("region", { name: "Workspace panel" });
  await expect(panel).toBeVisible();
  await page.keyboard.press("Control+1");
  await expect(panel.getByRole("tab", { name: /Changes/ })).toHaveAttribute("aria-selected", "true");
  await expect(panel.getByTestId("diff-view")).toBeVisible();

  // Revert with Tab + Enter; the confirm dialog takes focus.
  await tabTo(page, panel.getByRole("button", { name: "Revert app/main.py" }));
  await page.keyboard.press("Enter");
  const confirm = page.getByRole("alertdialog");
  await tabTo(page, confirm.getByRole("button", { name: "Revert file" }));
  await page.keyboard.press("Enter");
  await expect(panel.getByText("No changes yet")).toBeVisible();

  await tabTo(page, panel.getByRole("button", { name: "Undo last task" }));
  await page.keyboard.press("Enter");
  await tabTo(page, page.getByRole("alertdialog").getByRole("button", { name: "Undo last task" }));
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("list", { name: "Changed files" })).toContainText("app/main.py");

  // Command palette and shortcuts help.
  await page.keyboard.press("Control+k");
  await expect(page.getByRole("dialog", { name: "Command palette" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog", { name: "Command palette" })).toBeHidden();
  await tabTo(page, page.getByRole("button", { name: "Session actions" }));
  await page.keyboard.press("?");
  await expect(page.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeVisible();
  await page.keyboard.press("Escape");
});
