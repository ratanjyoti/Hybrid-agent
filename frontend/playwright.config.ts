import { defineConfig, devices } from "@playwright/test";

/** E2E against the compose stack in demo mode (plan 15). Run: docker compose --profile e2e run --rm e2e */
export default defineConfig({
  testDir: "tests/e2e",
  outputDir: "test-results",
  timeout: 240_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  globalSetup: "./tests/e2e/global-setup.ts",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3400",
    storageState: "test-results/.auth.json",
    // API calls from tests (fixtures) must pass the CSRF origin check like the browser does.
    extraHTTPHeaders: { Origin: new URL(process.env.E2E_BASE_URL ?? "http://localhost:3400").origin },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    viewport: { width: 1440, height: 900 },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
});
