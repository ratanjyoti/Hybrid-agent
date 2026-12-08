import { expect, type APIRequestContext, type Page } from "@playwright/test";

export type Theme = "light" | "dark";

/** Apply a theme before the first paint (the app reads `ca-theme` from localStorage). */
export async function useTheme(page: Page, theme: Theme) {
  await page.addInitScript((t) => window.localStorage.setItem("ca-theme", t), theme);
}

export function uniqueName(prefix: string) {
  return `${prefix}-${Date.now().toString(36)}`;
}

/** Create a project from the fastapi template through the API and wait until it is ready. */
export async function createProjectApi(request: APIRequestContext, name: string): Promise<string> {
  const res = await request.post("/api/v1/projects", { data: { name, source: { type: "empty", template: "fastapi" } } });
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
      timeout: 60_000,
    })
    .toBe("idle");
  return session.id;
}

export const QUICK_EDIT = "[fake:quick_edit] add a hello endpoint";
