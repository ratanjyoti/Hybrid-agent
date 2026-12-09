import { mkdirSync } from "node:fs";
import net from "node:net";

import { request, type FullConfig } from "@playwright/test";

/**
 * 1. Inside the e2e container, forward localhost:<port> to the proxy service (E2E_PROXY=proxy:80) so the browser uses
 *    the app's real origin (http://localhost:3400) and passes the API's CSRF origin check.
 * 2. Sign in once through the API and keep the cookie for every test. Credentials come from the environment.
 * 3. Teardown: delete the "Test: ..." projects this run created (older ones are left alone), unless E2E_KEEP=1.
 */
export default async function globalSetup(config: FullConfig) {
  const baseURL = config.projects[0].use.baseURL!;
  const startedAt = Date.now();
  let server: net.Server | null = null;
  const target = process.env.E2E_PROXY;
  if (target) {
    const [host, port] = target.split(":");
    const listenPort = Number(new URL(baseURL).port || 80);
    server = net.createServer((client) => {
      const upstream = net.connect(Number(port || 80), host);
      client.pipe(upstream).pipe(client);
      const close = () => {
        client.destroy();
        upstream.destroy();
      };
      client.on("error", close);
      upstream.on("error", close);
    });
    await new Promise<void>((resolve) => server!.listen(listenPort, "127.0.0.1", resolve));
  }

  mkdirSync("test-results", { recursive: true });
  const ctx = await request.newContext({ baseURL, extraHTTPHeaders: { Origin: new URL(baseURL).origin } });
  const me = await ctx.get("/api/v1/auth/me");
  if (me.status() === 401) {
    const email = process.env.ADMIN_EMAIL;
    const password = process.env.ADMIN_PASSWORD;
    if (!email || !password) throw new Error("ADMIN_EMAIL and ADMIN_PASSWORD must be set for the e2e run");
    const res = await ctx.post("/api/v1/auth/login", { data: { email, password } });
    if (!res.ok()) throw new Error(`Sign-in failed: HTTP ${res.status()}`);
  }
  await ctx.storageState({ path: "test-results/.auth.json" });
  await ctx.dispose();
  return async () => {
    if (!process.env.E2E_KEEP) await deleteTestProjects(baseURL, startedAt);
    server?.close();
  };
}

type ProjectRow = { id: string; name: string; created_at: string };

/** Delete the e2e projects created since `since` (ms). Failures are logged, never fatal. */
async function deleteTestProjects(baseURL: string, since: number) {
  const ctx = await request.newContext({
    baseURL,
    storageState: "test-results/.auth.json",
    extraHTTPHeaders: { Origin: new URL(baseURL).origin },
  });
  try {
    const mine: ProjectRow[] = [];
    let cursor = "";
    do {
      const res = await ctx.get(`/api/v1/projects?limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`);
      if (!res.ok()) break;
      const page = (await res.json()) as { items: ProjectRow[]; next_cursor: string | null };
      mine.push(...page.items.filter((p) => p.name.startsWith("Test: ") && Date.parse(p.created_at) >= since - 5_000));
      cursor = page.next_cursor ?? "";
    } while (cursor);
    for (const p of mine) {
      const res = await ctx.delete(`/api/v1/projects/${p.id}?confirm=${encodeURIComponent(p.name)}`);
      if (!res.ok()) console.warn(`Could not delete test project ${p.name}: HTTP ${res.status()}`);
    }
    if (mine.length) console.log(`Deleted ${mine.length} test projects.`);
  } finally {
    await ctx.dispose();
  }
}
