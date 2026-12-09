import { expect, test } from "@playwright/test";

/**
 * M9 (plan 15, 16): start a demo evaluation run from the Evals page (one task, hybrid vs frontier only), follow it to
 * the end, read the metrics, the paired comparison and the per-task matrix with links to the sessions.
 */
test("evals: start a demo run and read the paired comparison", async ({ page }) => {
  test.setTimeout(900_000);
  await page.goto("/evals");
  await expect(page.getByRole("heading", { name: "Evals", level: 1 })).toBeVisible();
  await page.getByRole("button", { name: "New run" }).first().click();
  const dialog = page.getByTestId("new-eval-dialog");
  await expect(dialog.getByRole("checkbox", { name: /Hybrid/ })).toBeChecked();
  await expect(dialog.getByRole("checkbox", { name: /Frontier only/ })).toBeChecked();
  await dialog.getByLabel("Tasks").fill("1");
  await expect(dialog.getByTestId("eval-estimate")).toContainText("2 task runs");
  await expect(dialog.getByTestId("eval-estimate")).toContainText("Demo mode");
  const start = dialog.getByRole("button", { name: "Start run" });
  await expect(start).toBeDisabled(); // the cost cap is required
  await dialog.getByLabel("Cost cap (USD)").fill("1");
  await start.click();

  await page.waitForURL(/\/evals\/[0-9A-Z]+$/);
  // Next keeps the list page mounted but hidden after navigating, so look only inside the run's own view.
  const detail = page.getByTestId("eval-run-detail");
  await expect(detail.getByTestId("eval-status")).toHaveAttribute("data-status", "done", { timeout: 840_000 });
  await expect(detail.getByTestId("eval-metrics")).toContainText("Resolved");
  await expect(detail.getByTestId("eval-comparison")).toContainText("Paired comparison: Hybrid vs Frontier only");
  await expect(detail.getByTestId("eval-comparison")).toContainText("McNemar exact p");
  const cells = detail.getByTestId("eval-matrix").getByTestId("eval-cell");
  await expect(cells).toHaveCount(2);
  await expect(cells.first()).toHaveAttribute("data-result", "pass"); // demo mode applies the reference solution
  const report = await page.request.get(page.url().replace("/evals/", "/api/v1/evals/") + "/report");
  expect(await report.text()).toContain("## Paired comparison: hybrid vs frontier_only");

  // The run is listed; its sessions stay out of the sidebar.
  await page.getByRole("link", { name: "Evals" }).first().click();
  await expect(page.getByTestId("eval-runs").getByTestId("eval-run-row").first()).toContainText("2 / 2");
});
