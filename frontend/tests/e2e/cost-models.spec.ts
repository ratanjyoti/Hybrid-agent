import { expect, test } from "@playwright/test";

import { createProjectApi, createSessionApi, QUICK_EDIT, uniqueName } from "./helpers";

/**
 * M8 acceptance (plan 16): cost chip and popover, Usage page (KPIs, chart with a table view, models and sessions),
 * Models page (status, connection test with its cost), routing settings (save, reload, reset), and General chat.
 */
let sessionId = "";

test.beforeAll(async ({ request }, info) => {
  info.setTimeout(300_000);
  const projectId = await createProjectApi(request, uniqueName("Hello API usage"));
  sessionId = await createSessionApi(request, projectId, QUICK_EDIT);
});

test("cost chip opens a popover with the spend by model", async ({ page }) => {
  await page.goto(`/s/${sessionId}`);
  await expect(page.getByTestId("summary-card")).toBeVisible();
  await page.getByTestId("cost-chip").click();
  const pop = page.getByTestId("cost-popover");
  await expect(pop).toContainText("Session cost");
  await expect(pop).toContainText("Frontier-only cost (estimate)");
  await expect(pop).toContainText(/Demo open model/); // the by-model breakdown names the demo models
});

test("usage page: KPIs, chart and its table, models and sessions", async ({ page }) => {
  await page.goto("/usage");
  await expect(page.getByRole("heading", { name: "Usage", level: 1 })).toBeVisible();
  await expect(page.getByTestId("kpi")).toHaveCount(8);
  // Token efficiency (ADR 0010): tokens per resolved task, waste on replaced attempts, cached answers.
  const tokensSection = page.getByRole("region", { name: "Tokens" });
  await expect(tokensSection).toContainText("Tokens per resolved task");
  await expect(tokensSection).toContainText(/tokens in all/);
  await expect(tokensSection).toContainText("Wasted on replaced attempts");
  await page.getByRole("button", { name: "Show as table" }).click();
  await expect(page.getByTestId("spend-table")).toBeVisible();
  await expect(page.getByTestId("usage-models")).toContainText(/Demo open model/);
  await expect(page.getByTestId("usage-sessions")).toBeVisible();
  // ADR 0036: today's figures refresh while the page is open, and the chart can count tokens and calls ($0 on the
  // free open models).
  await expect(page.getByTestId("usage-live")).toContainText(/Today: \d[\d,]* model calls/);
  await page.getByRole("radio", { name: "Tokens" }).click();
  await expect(page.getByRole("heading", { name: "Tokens per day by tier" })).toBeVisible();
  await expect(page.getByTestId("spend-table")).not.toContainText("$");
  // The 7-day period is a filter: it still shows today's session.
  await page.getByRole("radio", { name: /7 days/ }).click();
  await expect(page.getByTestId("usage-models")).toContainText(/Demo open model/);
});

test("models page: status and a connection test that shows its cost", async ({ page }) => {
  await page.goto("/models");
  await expect(page.getByRole("heading", { name: "Models", level: 1 })).toBeVisible();
  const row = page.locator('[data-testid="model-row"][data-model="fake-open"]');
  await expect(row.getByTestId("model-status")).toBeVisible();
  await row.getByRole("button", { name: "Test connection" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText(/\$/); // the cost is named before anything is sent
  await dialog.getByRole("button", { name: "Send test request" }).click();
  await expect(page.getByText(/answered in .* s \(cost/)).toBeVisible();
});

test("routing settings: save a profile, reload, reset to file defaults", async ({ page }) => {
  await page.goto("/models");
  const card = page.getByTestId("routing-card");
  await expect(card.getByRole("radio", { name: "Hybrid" })).toHaveAttribute("aria-checked", "true");
  await card.getByRole("radio", { name: "Open only" }).click();
  await card.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Routing saved. New turns use it.")).toBeVisible();
  await page.reload();
  await expect(card.getByRole("radio", { name: "Open only" })).toHaveAttribute("aria-checked", "true");
  await expect(card.getByText("customised")).toBeVisible();

  await card.getByRole("button", { name: "Reset to file defaults" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: /Reset/ }).click();
  await expect(card.getByRole("radio", { name: "Hybrid" })).toHaveAttribute("aria-checked", "true");
  await expect(card.getByText("customised")).toBeHidden();
});

test("general chat: ask a question without a project", async ({ page, request }) => {
  await page.goto("/");
  await page.getByRole("combobox", { name: "Project" }).click();
  await page.getByRole("option", { name: "General chat (no project)" }).click();
  await expect(page.getByText("General chat: ask anything.")).toBeVisible();
  const input = page.getByRole("textbox", { name: "Message" });
  await input.fill("What is a closure in JavaScript?");
  await input.press("Enter");
  await page.waitForURL(/\/s\/[0-9A-Z]+$/, { timeout: 120_000 });
  await expect(page.getByTestId("user-message")).toContainText("closure");
  await expect(page.getByTestId("assistant-message").last()).toContainText(/demo mode/i, { timeout: 60_000 });

  // The chat project stays out of the project lists.
  const projects = (await (await request.get("/api/v1/projects")).json()) as { items: { name: string }[] };
  expect(projects.items.map((p) => p.name)).not.toContain("General chat");
});
