import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { createPlanSessionApi, createProjectApi, createSessionApi, QUICK_EDIT, uniqueName, useTheme, type Theme } from "./helpers";

/**
 * Axe on every main screen in light and dark (plan 7.9: zero serious or critical violations), and the screenshots at
 * 1440x900 and 390x844 kept in docs/screenshots (AGENTS.md).
 */
let sessionId = "";
let planDraftId = "";
let planDoneId = "";

test.beforeAll(async ({ request }, info) => {
  info.setTimeout(300_000);
  const projectId = await createProjectApi(request, uniqueName("Hello API screenshots"));
  sessionId = await createSessionApi(request, projectId, QUICK_EDIT);
  const blank = await createProjectApi(request, uniqueName("Greeter plan screenshots"), "blank");
  planDraftId = await createPlanSessionApi(request, blank, false);
  planDoneId = await createPlanSessionApi(request, blank, true);
});

type Screen = { name: string; open: (page: Page) => Promise<void>; signedOut?: boolean };

const SCREENS: Screen[] = [
  {
    name: "home",
    open: async (page) => {
      await page.goto("/");
      await expect(page.getByRole("heading", { name: "What do you want to build or ask?" })).toBeVisible();
      await expect(page.getByRole("heading", { name: "Recent sessions" })).toBeVisible();
    },
  },
  {
    name: "projects",
    open: async (page) => {
      await page.goto("/projects");
      await expect(page.getByRole("heading", { name: "Projects" })).toBeVisible();
      await expect(page.getByRole("main").getByText(/^Test: /).filter({ visible: true }).first()).toBeVisible();
    },
  },
  {
    name: "new-project",
    open: async (page) => {
      await page.goto("/projects");
      await page.getByRole("button", { name: "New project" }).first().click();
      await expect(page.getByRole("dialog", { name: "New project" })).toBeVisible();
    },
  },
  {
    name: "session",
    open: async (page) => {
      await page.goto(`/s/${sessionId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
    },
  },
  {
    name: "session-changes",
    open: async (page) => {
      await page.goto(`/s/${sessionId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
      await page.getByTestId("edit-card").first().getByRole("button", { name: "Open in Changes" }).click();
      await expect(page.locator(".monaco-diff-editor")).toBeVisible();
      await page.waitForTimeout(500);
    },
  },
  {
    name: "session-files",
    open: async (page) => {
      await page.goto(`/s/${sessionId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
      await page.keyboard.press("Control+2");
      const panel = page.getByRole("region", { name: "Workspace panel" });
      await panel.getByRole("button", { name: "README.md" }).click();
      await expect(panel.locator(".monaco-editor")).toBeVisible();
      await page.waitForTimeout(500);
    },
  },
  {
    name: "session-terminal",
    open: async (page) => {
      await page.goto(`/s/${sessionId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
      await page.keyboard.press("Control+3");
      await expect(page.getByTestId("terminal")).toContainText("py_compile");
    },
  },
  {
    name: "session-plan",
    open: async (page) => {
      await page.goto(`/s/${planDraftId}`);
      await expect(page.getByTestId("plan-card")).toHaveAttribute("data-status", "draft");
    },
  },
  {
    name: "session-tasks",
    open: async (page) => {
      await page.goto(`/s/${planDoneId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
      await expect(page.getByTestId("verification-card").first()).toBeVisible();
      await page.keyboard.press("Control+4");
      const rows = page.getByRole("region", { name: "Workspace panel" }).getByTestId("task-row");
      await expect(rows).toHaveCount(3);
      await rows.first().getByRole("button").first().click();
      await expect(page.getByTestId("task-detail")).toBeVisible();
    },
  },
  {
    name: "session-cost",
    open: async (page) => {
      await page.goto(`/s/${sessionId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
      await page.getByTestId("cost-chip").click();
      await expect(page.getByTestId("cost-popover")).toContainText(/Demo open model/);
    },
  },
  {
    name: "usage",
    open: async (page) => {
      await page.goto("/usage");
      await expect(page.getByTestId("usage-models")).toContainText(/Demo open model/);
      await page.waitForTimeout(800); // the chart animates in
    },
  },
  {
    name: "models",
    open: async (page) => {
      await page.goto("/models");
      await expect(page.getByTestId("models-table")).toBeVisible();
      await expect(page.getByTestId("routing-card")).toBeVisible();
    },
  },
  {
    name: "home-chat",
    open: async (page) => {
      await page.goto("/");
      await page.getByRole("combobox", { name: "Project" }).click();
      await page.getByRole("option", { name: "General chat (no project)" }).click();
      await expect(page.getByText("General chat: ask anything.")).toBeVisible();
    },
  },
  {
    name: "settings",
    open: async (page) => {
      await page.goto("/settings");
      await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
    },
  },
  {
    name: "sign-in",
    signedOut: true,
    open: async (page) => {
      await page.goto("/sign-in");
      await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
    },
  },
];

const VIEWPORTS = [
  { w: 1440, h: 900 },
  { w: 390, h: 844 },
];
const THEMES: Theme[] = ["light", "dark"];
const DIR = process.env.SCREENSHOT_DIR ?? "test-results/screenshots";

for (const theme of THEMES) {
  for (const vp of VIEWPORTS) {
    test.describe(`${theme} ${vp.w}x${vp.h}`, () => {
      for (const screen of SCREENS) {
        test(screen.name, async ({ browser }) => {
          const context = await browser.newContext({
            viewport: { width: vp.w, height: vp.h },
            storageState: screen.signedOut ? { cookies: [], origins: [] } : "test-results/.auth.json",
            reducedMotion: "reduce",
            colorScheme: theme,
          });
          const page = await context.newPage();
          await useTheme(page, theme);
          // The narrow layout keeps the panel closed; open it where the screen is about the panel.
          await screen.open(page);
          await expect(page.locator("html")).toHaveClass(new RegExp(theme));
          await page.screenshot({ path: `${DIR}/${screen.name}-${vp.w}x${vp.h}-${theme}.png` });
          if (vp.w === 1440) {
            const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
            const bad = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
            expect(
              bad.map(
                (v) =>
                  `${v.id} (${v.impact}): ${v.help} -> ${v.nodes
                    .slice(0, 5)
                    .map((n) => `${n.target.join(" ")}${v.id === "color-contrast" ? ` [${n.any[0]?.message ?? ""}]` : ""}`)
                    .join(" | ")}`,
              ),
            ).toEqual([]);
          }
          await context.close();
        });
      }
    });
  }
}
