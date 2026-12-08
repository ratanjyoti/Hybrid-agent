import { mkdirSync } from "node:fs";
import net from "node:net";

import { request, type FullConfig } from "@playwright/test";

/**
 * 1. Inside the e2e container, forward localhost:<port> to the proxy service (E2E_PROXY=proxy:80) so the browser uses
 *    the app's real origin (http://localhost:3400) and passes the API's CSRF origin check.
 * 2. Sign in once through the API and keep the cookie for every test. Credentials come from the environment.
 */
export default async function globalSetup(config: FullConfig) {
  const baseURL = config.projects[0].use.baseURL!;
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
    server?.close();
  };
}
