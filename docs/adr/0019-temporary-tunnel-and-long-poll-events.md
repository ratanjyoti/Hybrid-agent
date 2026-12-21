# ADR 0019: Temporary tunnel from the owner's PC, and long-poll events

- Status: accepted, **temporary**: until the dedicated server of ADR 0018 exists
- Date: 2026-12-11
- Changes:
  - ADR 0018: the backend may run on the owner's PC for now;
  - plan section 4.6 (SSE): adds an optional long-poll mode;
  - `APP_ORIGIN` takes several addresses;
  - the cookie gets `Secure` on HTTPS requests.

## Context
- **First deploy.** The first Vercel build failed on purpose: no backend address was set (ADR 0018 guard). There is no
  server yet.
- **Owner's choice.** The owner chose to run the backend on this PC behind a Cloudflare quick tunnel
  (`cloudflared tunnel --url`). ADR 0018 had rejected that option as the permanent design. It is used here only as a
  stopgap.
- **What tests found:**
  - Sign-in, the `Origin` check and the cookie work through Vercel and the tunnel.
  - Live events did not. The API streams at once: the first bytes arrive in 0.0 s inside Docker. Through the quick
    tunnel, though, no bytes arrived in 40 s, not even the 15 s keep-alive pings. The tunnel holds a response until it
    ends. Quick tunnels are known not to stream server-sent events.

## Decision
- **Tunnel.**
  - A `cloudflared` container on the compose network forwards to `api:8000` only. The web UI and Postgres are not
    exposed.
  - Its `https://…trycloudflare.com` address is `BACKEND_ORIGIN` in the Vercel project. It is not written in the repo.
  - Steps are in `docs/deploy.md` ("Temporary: backend on this PC").
- **Long-poll events.** With `SSE_LONG_POLL_S` > 0, each events response ends 0.3 s after it has sent events, or after
  that many idle seconds.
  - The client already resumes from its last seq, so no event is lost. It now treats a clean end as normal and asks
    again after 250 ms. Before, a clean end counted as a failure, with backoff and a "reconnecting" badge.
  - With the default of 0, the plan 4.6 behaviour is unchanged.
  - The tunnel setup uses 25 s.
- **Several origins.** `APP_ORIGIN` is a comma list. Both `http://localhost:3400` (with `127.0.0.1`) and the Vercel
  production addresses can sign in. When it is empty the old default applies.
  - An entry may hold one `*`, matching letters, digits and hyphens inside one host label. Then
    `https://<project>-*-<team>.vercel.app` covers the project's other Vercel addresses: the git-branch alias and each
    deployment's own URL. The owner opened one of those and could not sign in.
  - A `*` never matches a dot, so it cannot reach another domain.
  - Vercel puts its own login in front of those addresses.
- **HTTPS cookie.** The session cookie gets `Secure` when the request came over HTTPS (`X-Forwarded-Proto: https`), as
  every request through Vercel does. Plain `http://localhost` still works with `COOKIE_SECURE=false`. A forged header
  can only add the flag, never remove it.

## Consequences
- **Risk: Docker control on the owner's PC.** This PC also runs other projects' containers. Anyone who gets past
  sign-in can run code in sandboxes next to them, because the worker controls this PC's Docker engine.
  - Protections: the 20-character admin password, the sign-in limit, and the budget caps. Behind the tunnel, every
    request comes from the tunnel container's address, so the limit of 10 attempts a minute is shared by all callers.
  - **Stop the tunnel when the demo or test is over** (`docker rm -f ca-tunnel`). Move to the server of ADR 0018 for
    anything longer.
- **The PC must stay on.** If the tunnel restarts, it gets a new address. Then update `BACKEND_ORIGIN` on Vercel and
  redeploy (`docs/deploy.md`).
  - Seen on 2026-12-12 and 2026-12-13: a sleep or network drop is enough. Cloudflare deletes the quick tunnel, and
    cloudflared retries forever with `Unauthorized: Tunnel not found`. Vercel answers 502 on `/api/*`.
  - `scripts/vercel-tunnel.sh refresh` starts a new tunnel, updates `BACKEND_ORIGIN` and redeploys.
  - A stable address needs the server of ADR 0018, or a named tunnel on a Cloudflare account with a domain.
- **Latency.** Live events arrive in batches. On a test session, an event published 3 s into an idle response arrived
  0.9 s later through Vercel and the tunnel. Each open session page makes about one request every 25 s when idle.
- **Checked on 2026-12-11 (production on Vercel through the tunnel):**
  - healthz 200; `/auth/me` 401 before sign-in;
  - sign-in 200 with the Vercel `Origin` and 403 with a foreign one;
  - the cookie is `HttpOnly; SameSite=Lax; Secure`, then `/auth/me` 200;
  - the session list returns 200;
  - the full event replay arrives (172 lines, as on localhost);
  - a live event arrives.
- **Still VERIFY:**
  - the largest upload Vercel forwards;
  - whether Vercel itself buffers a stream when a backend does stream. It cannot be seen through the quick tunnel.
- **Tests:**
  - `tests/integration/test_sse_long_poll.py`: the replay ends early; an idle response ends at the limit; a live event
    ends a waiting response; the default stays open.
  - `test_m1_api.py::test_cookie_secure_when_the_browser_used_https`.
  - `test_core.py::test_origin_check_several_origins` and `test_origin_check_pattern_for_one_vercel_project`.

## Correction (2026-12-14, ADR 0040)
- **The sign-in limit was not shared by all callers.** Consequences above says every request behind the tunnel
  comes from the tunnel container's address, so all callers share one bucket of 10 attempts a minute. That was
  wrong.
  - Uvicorn runs with `--forwarded-allow-ips='*'`, so the limit counted per LEFTMOST `X-Forwarded-For` entry.
  - The browser chooses that entry. Through the tunnel the forged value always won; through Vercel it sometimes
    did (QA finding AUTH-SECURITY-01).
  - So each caller had a bucket of their own choosing. A caller could get unlimited guesses, or fill the owner's
    bucket.
- **Now (ADR 0040):** a limit per account (10 failures in 15 minutes), plus a limit of 30 a minute per address. The
  address is the RIGHTMOST `X-Forwarded-For` entry, which the proxy next to the API writes.
- **The `*` in `APP_ORIGIN`** now matches letters and digits only: no hyphen and no dot. It still covers each
  deployment's own URL. A git-branch alias (`<project>-git-<branch>-<team>.vercel.app`) has to be listed in full.
