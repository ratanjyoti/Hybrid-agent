import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import {
  createPlanSessionApi,
  createProjectApi,
  createSessionApi,
  finishedEvalRunApi,
  QUICK_EDIT,
  uniqueName,
  useTheme,
  type Theme,
} from "./helpers";

/**
 * Axe on every main screen in light and dark (plan 7.9: zero serious or critical violations), and the screenshots at
 * 1440x900 and 390x844 kept in docs/screenshots (AGENTS.md).
 */
let sessionId = "";
let planDraftId = "";
let planDoneId = "";
let evalRunId = "";

type Need = "session" | "plan" | "eval";
const prepared: Partial<Record<Need, Promise<void>>> = {};

/** Create a screen's data the first time a selected screen needs it (`-g eval` never builds the template project). */
async function prepare(request: APIRequestContext, need: Need): Promise<void> {
  prepared[need] ??= (async () => {
    if (need === "session") {
      const projectId = await createProjectApi(request, uniqueName("Hello API screenshots"));
      sessionId = await createSessionApi(request, projectId, QUICK_EDIT);
    } else if (need === "plan") {
      const blank = await createProjectApi(request, uniqueName("Greeter plan screenshots"), "blank");
      planDraftId = await createPlanSessionApi(request, blank, false);
      planDoneId = await createPlanSessionApi(request, blank, true);
    } else {
      evalRunId = await finishedEvalRunApi(request);
    }
  })();
  await prepared[need];
}

type Screen = { name: string; open: (page: Page) => Promise<void>; signedOut?: boolean; needs?: Need[] };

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
      await expect(
        page
          .getByRole("main")
          .getByText(/^Test: /)
          .filter({ visible: true })
          .first(),
      ).toBeVisible();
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
    needs: ["session"],
    open: async (page) => {
      await page.goto(`/s/${sessionId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
    },
  },
  {
    name: "session-changes",
    needs: ["session"],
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
    needs: ["session"],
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
    needs: ["session"],
    open: async (page) => {
      await page.goto(`/s/${sessionId}`);
      await expect(page.getByTestId("summary-card")).toBeVisible();
      await page.keyboard.press("Control+3");
      await expect(page.getByTestId("terminal")).toContainText("py_compile");
    },
  },
  {
    name: "session-plan",
    needs: ["plan"],
    open: async (page) => {
      await page.goto(`/s/${planDraftId}`);
      await expect(page.getByTestId("plan-card")).toHaveAttribute("data-status", "draft");
    },
  },
  {
    name: "session-tasks",
    needs: ["plan"],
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
    needs: ["session"],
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
      // ADR 0038: Home starts with no project.
      await expect(page.getByRole("combobox", { name: "Project" })).toContainText("No project");
      await expect(page.getByText("No project: questions are answered here.")).toBeVisible();
    },
  },
  {
    name: "evals",
    needs: ["eval"],
    open: async (page) => {
      await page.goto("/evals");
      await expect(page.getByTestId("eval-run-row").first()).toBeVisible();
    },
  },
  {
    name: "eval-new",
    open: async (page) => {
      await page.goto("/evals");
      await page.getByRole("button", { name: "New run" }).first().click();
      await expect(page.getByTestId("eval-estimate")).toContainText("task runs");
    },
  },
  {
    name: "eval-run",
    needs: ["eval"],
    open: async (page) => {
      await page.goto(`/evals/${evalRunId}`);
      await expect(page.getByTestId("eval-comparison")).toBeVisible();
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
        test(screen.name, async ({ browser, request }) => {
          if (screen.needs) {
            test.setTimeout(900_000);
            for (const need of screen.needs) await prepare(request, need);
          }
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
          // Rows fade in as their data arrives: wait for running animations so nothing is captured half-drawn.
          await page.waitForFunction(() =>
            document.getAnimations().every((a) => a.playState !== "running" || a.effect?.getComputedTiming().iterations === Infinity),
          );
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
