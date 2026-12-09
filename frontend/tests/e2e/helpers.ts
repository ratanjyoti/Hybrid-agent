import { expect, type APIRequestContext, type Page } from "@playwright/test";

export type Theme = "light" | "dark";

/** Apply a theme before the first paint (the app reads `ca-theme` from localStorage). */
export async function useTheme(page: Page, theme: Theme) {
  await page.addInitScript((t) => window.localStorage.setItem("ca-theme", t), theme);
}

/** Every project a test creates starts with this, so the teardown can find and delete it. */
export const TEST_PREFIX = "Test: ";

/** A readable, unique project name, e.g. "Test: Greeter library (14:05:12)". */
export function uniqueName(label: string) {
  const t = new Date().toISOString().slice(11, 19);
  return `${TEST_PREFIX}${label} (${t}.${Math.floor(Math.random() * 1000)})`;
}

/** Create a project from a template (default fastapi) through the API and wait until it is ready. */
export async function createProjectApi(request: APIRequestContext, name: string, template = "fastapi"): Promise<string> {
  const res = await request.post("/api/v1/projects", { data: { name, source: { type: "empty", template } } });
  expect(res.ok(), await res.text()).toBeTruthy();
  const { id } = (await res.json()) as { id: string };
  await expect
    .poll(async () => ((await (await request.get(`/api/v1/projects/${id}`)).json()) as { status: string }).status, { timeout: 60_000 })
    .toBe("ready");
  return id;
}

/** Start a session with a message through the API and wait for the turn to finish. */
export async function createSessionApi(request: APIRequestContext, projectId: string, text: string): Promise<string> {
  const res = await request.post(`/api/v1/projects/${projectId}/sessions`, {
    data: { text, mode: "build", policy: "auto", mentions: [] },
    headers: { "Idempotency-Key": `${Date.now()}-${Math.random()}` },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const { session } = (await res.json()) as { session: { id: string } };
  await expect
    .poll(async () => ((await (await request.get(`/api/v1/sessions/${session.id}`)).json()) as { status: string }).status, {
      timeout: 180_000,
    })
    .toBe("idle");
  return session.id;
}

export const QUICK_EDIT = "[fake:quick_edit] add a hello endpoint";

export const PLAN_DEMO = "[fake:plan_demo] build a greeter library";

async function waitStatus(request: APIRequestContext, sessionId: string, status: string) {
  await expect
    .poll(async () => ((await (await request.get(`/api/v1/sessions/${sessionId}`)).json()) as { status: string }).status, {
      timeout: 90_000,
    })
    .toBe(status);
}

/** Start a plan-mode session on a Blank project; wait for the plan, and optionally approve it and wait for the tasks. */
export async function createPlanSessionApi(request: APIRequestContext, projectId: string, approve: boolean): Promise<string> {
  const res = await request.post(`/api/v1/projects/${projectId}/sessions`, {
    data: { text: PLAN_DEMO, mode: "plan", policy: "auto", mentions: [] },
    headers: { "Idempotency-Key": `${Date.now()}-${Math.random()}` },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const { session } = (await res.json()) as { session: { id: string } };
  await waitStatus(request, session.id, "waiting_approval");
  if (approve) {
    const plan = (await (await request.get(`/api/v1/sessions/${session.id}/plan`)).json()) as { id: string };
    const ok = await request.post(`/api/v1/plans/${plan.id}/approve`, { data: {} });
    expect(ok.ok(), await ok.text()).toBeTruthy();
    await waitStatus(request, session.id, "idle");
  }
  return session.id;
}

/** The newest finished evaluation run, or a new demo run (two tasks, hybrid vs frontier only) once it is done. */
export async function finishedEvalRunApi(request: APIRequestContext): Promise<string> {
  const runs = (await (await request.get("/api/v1/evals")).json()) as { items: { id: string; status: string }[] };
  const done = runs.items.find((r) => r.status === "done");
  if (done) return done.id;
  const res = await request.post("/api/v1/evals", { data: { profiles: ["hybrid", "frontier_only"], limit: 2, max_usd: "1" } });
  expect(res.ok(), await res.text()).toBeTruthy();
  const { id } = (await res.json()) as { id: string };
  await expect
    .poll(async () => ((await (await request.get(`/api/v1/evals/${id}`)).json()) as { status: string }).status, {
      timeout: 840_000,
      intervals: [5_000],
    })
    .toBe("done");
  return id;
}
