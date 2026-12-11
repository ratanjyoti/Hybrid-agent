# ADR 0018: Frontend on Vercel, backend on a Docker server

- Status: accepted. Deployed on 2026-12-11. Until a server exists, the backend runs temporarily on the owner's PC
  behind a tunnel (ADR 0019).
- Date: 2026-12-11
- Changes:
  - plan section 11 (Docker and local run) and section 12 (exposure: the app was bound to 127.0.0.1);
  - brings part of P3-7 (deployment) forward.

## Context
The owner wants the app on Vercel. The app was built as a local single-user tool. Vercel can host only part of it:
- The Next.js frontend fits Vercel.
- The backend does not. It needs long-running processes (API with SSE, worker, Postgres, Redis) and a Docker engine
  for the per-session sandboxes.

The owner chose this split over two alternatives:
- the backend on their PC through a tunnel;
- one server running everything without Vercel.

## Decision
- **Vercel.**
  - Vercel hosts `frontend/`.
  - `next.config.ts` forwards `/api/*` to `BACKEND_ORIGIN` when that is set, so the browser stays on one origin. The
    session cookie stays first-party and the client code is unchanged.
  - On Vercel the build fails without an `https://` `BACKEND_ORIGIN`.
  - The app sets the security headers that Caddy sets locally.
  - The standalone output is used only for the Docker image.
- **Server.** The backend runs on a dedicated Linux server with
  `docker compose -f docker-compose.yml -f deploy/docker-compose.server.yml`.
  - Caddy serves only `/api/*` on `API_DOMAIN`, on ports 80 and 443, with automatic HTTPS and HSTS.
  - Password sign-in and an HTTPS-only cookie are forced.
  - `APP_ORIGIN` must be the Vercel address. It is the only origin allowed to change state.
  - The web service does not run there.
- **Local run unchanged.** With `BACKEND_ORIGIN` unset and without the override file, nothing changes.
- **Guide.** The steps are in `docs/deploy.md`.

## Consequences
- **Public sign-in page.** The admin password, the per-IP sign-in limit and the USD budget caps are the protection.
  - Behind Vercel, many users share Vercel's IPs, so the sign-in limit is effectively shared. That is stricter, not
    weaker.
- **Docker control.** The worker still controls the server's Docker engine, so the server must be dedicated to this
  app. Remote sandboxes (P3) would remove this.
- **Preview deployments** cannot sign in, because `APP_ORIGIN` lists only the production addresses (a comma list since
  ADR 0019).
- **VERIFY on the first deploy** (`docs/deploy.md` step 4; results in ADR 0019):
  - whether Vercel's proxy passes the `Origin` header and `Set-Cookie`;
  - whether it keeps SSE streams open (the client reconnects from the last event if not);
  - the largest upload it forwards.
  - Vercel waits up to 120 s for the backend to start answering.
- **Checked locally:**
  - a Vercel-mode build (no standalone output, rewrite present);
  - the guard against a missing or `http://` backend;
  - `/api` forwarded to the running API through the rewrite (healthz 200, auth 401 from the API);
  - the server compose file merged and its Caddyfile validated.
