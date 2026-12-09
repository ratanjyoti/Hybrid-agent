import { expect, test } from "@playwright/test";

import { QUICK_EDIT, uniqueName } from "./helpers";

/**
 * M6 acceptance (plan 16): create a project, send `[fake:quick_edit] add a hello endpoint`, see streaming text,
 * collapsed tool lines, an edit card and a green command card; open Changes and the diff; revert the file; undo.
 */
test("quick edit: create a project, run the agent, review, revert and undo", async ({ page }) => {
  const name = uniqueName("Hello API quick edit");

  // Create a project from the FastAPI template with the New project dialog.
  await page.goto("/projects");
  await page.getByRole("button", { name: "New project" }).first().click();
  const dialog = page.getByRole("dialog", { name: "New project" });
  await dialog.getByRole("tab", { name: "Empty" }).click();
  await dialog.getByText("FastAPI service").click();
  await dialog.getByLabel("Name").fill(name);
  await dialog.getByRole("button", { name: "Create project" }).click();
  await expect(dialog).toBeHidden();
  const row = page.getByRole("row").filter({ hasText: name });
  await expect(row).toBeVisible();
  await expect(row.getByText("Importing...")).toBeHidden({ timeout: 60_000 });

  // Home: the new project is picked; send the demo request.
  await page.goto("/");
  await expect(page.getByRole("combobox", { name: "Project" })).toContainText(name);
  const input = page.getByRole("textbox", { name: "Message" });
  await input.fill(QUICK_EDIT);
  await input.press("Enter");
  await page.waitForURL(/\/s\/[0-9A-Z]+$/);

  // The transcript: user message, streamed assistant text, folded tool lines, edit card, green command card.
  await expect(page.getByTestId("user-message")).toContainText("add a hello endpoint");
  await expect(page.getByTestId("assistant-message").filter({ hasText: "The app has one route" })).toBeVisible();
  const group = page.getByTestId("tool-group").first();
  await expect(group).toContainText(/Explored .*file/);
  const edit = page.getByTestId("edit-card").first();
  await expect(edit).toContainText("app/main.py");
  await expect(edit).toContainText("+");
  await expect(edit).toContainText("/hello");
  const command = page.getByTestId("command-card").first();
  await expect(command).toHaveAttribute("data-status", "success");
  await expect(command).toContainText("exit 0");
  await expect(page.getByTestId("summary-card")).toBeVisible({ timeout: 180_000 });
  await expect(page.getByTestId("status-pill")).toHaveAttribute("data-status", "done");

  // Expand the tool group: one row per call.
  await group.getByRole("button").first().click();
  await expect(group.getByRole("button", { name: /^Read app\/main\.py/ })).toBeVisible();

  // Open in Changes: the diff of app/main.py.
  await edit.getByRole("button", { name: "Open in Changes" }).click();
  const panel = page.getByRole("region", { name: "Workspace panel" });
  await expect(panel.getByRole("tab", { name: /Changes/ })).toHaveAttribute("aria-selected", "true");
  await expect(panel.getByRole("list", { name: "Changed files" })).toContainText("app/main.py");
  await expect(panel.getByTestId("diff-view")).toBeVisible();
  await panel.getByRole("radio", { name: "Text" }).click();
  await expect(panel.getByTestId("diff-view")).toContainText('+@app.get("/hello")');

  // Revert the file.
  await panel.getByRole("button", { name: "Revert app/main.py" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Revert file" }).click();
  await expect(page.getByText("Reverted app/main.py")).toBeVisible();
  await expect(panel.getByText("No changes yet")).toBeVisible();

  // Undo: back to the last checkpoint (the agent's finished task), so the change returns.
  await panel.getByRole("button", { name: "Undo last task" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Undo last task" }).click();
  await expect(page.getByText("Undone")).toBeVisible();
  await expect(panel.getByRole("list", { name: "Changed files" })).toContainText("app/main.py");

  // The Files tab shows the file; the Terminal tab shows the agent's command.
  await panel.getByRole("tab", { name: "Files" }).click();
  await panel.getByRole("treeitem", { name: "app" }).getByRole("button").first().click();
  await panel.getByRole("button", { name: "main.py" }).click();
  await expect(panel.locator(".monaco-editor")).toBeVisible();
  await panel.getByRole("tab", { name: "Terminal" }).click();
  await expect(panel.getByTestId("terminal")).toContainText("py_compile");
});
