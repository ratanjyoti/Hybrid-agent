import { expect, test } from "@playwright/test";

import { createProjectApi, PLAN_DEMO, uniqueName } from "./helpers";

/**
 * M7 acceptance (plan 16): a request that needs a plan shows a plan card; approving it runs three tasks, each verified
 * by its acceptance check; the Tasks tab shows every task with its model and cost.
 */
test("plan: propose, approve, three tasks pass, Tasks tab shows models and costs", async ({ page, request }) => {
  const projectId = await createProjectApi(request, uniqueName("Greeter library plan"), "blank");

  const res = await request.post(`/api/v1/projects/${projectId}/sessions`, {
    data: { text: PLAN_DEMO, mode: "build", policy: "auto", mentions: [] },
    headers: { "Idempotency-Key": `${Date.now()}-${Math.random()}` },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const { session } = (await res.json()) as { session: { id: string } };
  await page.goto(`/s/${session.id}`);
  await expect(page.getByTestId("user-message")).toContainText("build a greeter library");

  // The plan card: title, sections, three tasks with their acceptance checks.
  const card = page.getByTestId("plan-card");
  await expect(card).toHaveAttribute("data-status", "draft", { timeout: 60_000 });
  await expect(card).toContainText("Greeter library");
  await expect(card.getByRole("list", { name: "Tasks" }).getByRole("listitem")).toHaveCount(3);
  await expect(card).toContainText("test -s docs/usage.md");

  // Edit mode shows editable rows; discard, then approve.
  await card.getByRole("button", { name: "Edit tasks" }).click();
  await expect(card.getByLabel("Task 1 title")).toHaveValue("Write the project overview");
  await card.getByRole("button", { name: "Discard edits" }).click();
  await card.getByRole("button", { name: "Approve and build" }).click();
  await expect(card).toHaveAttribute("data-status", "approved");

  // Each task is verified; the session ends with a summary.
  await expect(page.getByTestId("summary-card")).toBeVisible({ timeout: 90_000 });
  const checks = page.getByTestId("verification-card");
  await expect(checks).toHaveCount(3);
  for (const c of await checks.all()) await expect(c).toHaveAttribute("data-status", "passed");

  // Tasks tab: three passed tasks with a model and a cost; expanding shows the checks and the routing reason.
  await page.keyboard.press("Control+4");
  const panel = page.getByRole("region", { name: "Workspace panel" });
  const rows = panel.getByTestId("task-row");
  await expect(rows).toHaveCount(3);
  for (const r of await rows.all()) {
    await expect(r).toHaveAttribute("data-status", "passed");
    await expect(r.getByTestId("task-model")).toBeVisible();
    await expect(r.getByTestId("task-cost")).toHaveText(/\$/);
  }
  await expect(panel).toContainText("Greeter library");
  await rows.first().getByRole("button").first().click();
  const detail = panel.getByTestId("task-detail");
  await expect(detail).toContainText("Acceptance checks");
  await expect(detail).toContainText("grep -q Greeter README.md");
  await expect(detail).toContainText("Why this model");
});
