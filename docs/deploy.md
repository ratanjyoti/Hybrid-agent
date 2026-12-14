# Deploy: frontend on Vercel, backend on a server (ADR 0018)

The web app runs on Vercel. Everything else runs on one Linux server with Docker: the API, worker, Postgres, Redis and
the sandboxes. Vercel cannot host these parts: they are long-running processes, and the sandboxes need a Docker engine.
The browser only talks to the Vercel address. Vercel forwards `/api/*` to the server, so the sign-in cookie stays
first-party.

```
browser ──https──> your-app.vercel.app ──/api/*──> https://API_DOMAIN (Caddy) ──> api, worker, db, redis, sandboxes
```

## 1. Create the Vercel project first (its address is needed on the server)
1. Sign in to the CLI: `vercel login`.
2. Link the project from the `frontend` folder: `cd frontend`, then `vercel link`. Create a new project; its root
   directory is `frontend`.
3. Note the production address, for example `https://your-app.vercel.app`. A custom domain works too.

## 2. The server
- **Size.** A dedicated Linux server (for example Ubuntu 24.04) with at least 4 vCPU, 8 GB RAM and 60 GB disk. Each
  sandbox may use 2 CPUs and 4 GB (`SANDBOX_CPUS`, `SANDBOX_MEMORY`).
- **Nothing else on it.** The worker controls the server's Docker engine.
- **Install** Docker Engine with the compose plugin.
- **Firewall.** Open only ports 22, 80 and 443.
- **DNS.** Point a DNS name at the server's IP, for example an A record `api.example.com`. This is `API_DOMAIN`. Caddy
  gets the HTTPS certificate for it from Let's Encrypt on first start, which needs ports 80 and 443 open.

```bash
git clone https://github.com/ratanjyoti/Hybrid-agent.git coding-agent && cd coding-agent
cp .env.example .env    # then edit .env, see below
docker compose --profile build build sandbox
docker compose -f docker-compose.yml -f deploy/docker-compose.server.yml up -d --build
curl https://$API_DOMAIN/api/v1/healthz        # {"status":"ok"}
```

### Settings in the server's `.env`
- Required for the server:
  - `API_DOMAIN`: the server's DNS name.
  - `ACME_EMAIL`: the email for the certificate.
  - `APP_ORIGIN`: the Vercel production address from step 1.
- Secrets. Use long random values, for example `openssl rand -hex 32`:
  - `APP_SECRET_KEY`;
  - `POSTGRES_PASSWORD`;
  - `ADMIN_EMAIL`;
  - a strong `ADMIN_PASSWORD`, since this is a public sign-in page.
- Models:
  - `LLM_MODE=live`, with the model keys (`ANTHROPIC_API_KEY`, `NVIDIA_API_KEY`, `_2`, `_3`, …);
  - the budget caps in USD. Anyone who signs in can spend them.
- Set by `deploy/docker-compose.server.yml`, so you don't need to:
  - `AUTH_MODE=password` and `COOKIE_SECURE=true`;
  - `APP_BIND=0.0.0.0`;
  - ports 80 and 443, with only `/api/*` served;
  - the web service, which does not run.

## 3. Deploy the frontend
From `frontend/`:

```bash
vercel env add BACKEND_ORIGIN production     # value: https://API_DOMAIN (must start with https://)
vercel --prod
```

The build fails on purpose if `BACKEND_ORIGIN` is missing or not `https://`.

## 4. Check after the first deploy
Checked on 2026-12-11 through the temporary tunnel (ADR 0019); repeat the checks on a server:
- Sign in at the Vercel address.
  - The API accepts state-changing requests only when their `Origin` is in `APP_ORIGIN`. Vercel passes the `Origin`
    header through: sign-in gives 200, and a foreign `Origin` gives 403.
  - The cookie is set (`HttpOnly; SameSite=Lax; Secure`).
- Run a session and watch its events arrive live.
  - Through the quick tunnel the events arrive only with `SSE_LONG_POLL_S` > 0 (ADR 0019).
  - Behind a real server, still VERIFY whether Vercel keeps an open stream flowing. If not, set `SSE_LONG_POLL_S=25`
    there too.
- Upload a project zip (still VERIFY). Vercel may limit the size of forwarded request bodies. The local limit is
  `MAX_UPLOAD_MB`. Note the largest zip that works.
- Only the addresses listed in `APP_ORIGIN` can sign in. Other Vercel addresses of the project (branch alias, deployment
  URLs) need a `https://<project>-*-<team>.vercel.app` entry (ADR 0019).

## Temporary: backend on this PC (ADR 0019)
Without a server, the backend can run on this PC behind a Cloudflare quick tunnel. Only for a demo or a test:
- The tunnel makes the sign-in page public.
- The worker controls this PC's Docker engine.
- Stop the tunnel when you are done.

1. In `.env`, set:
   - `APP_ORIGIN=http://localhost:3400,http://127.0.0.1:3400,https://<your-app>.vercel.app,https://<project>-*-<team>.vercel.app`.
     Add every production alias Vercel shows. The `*` entry lets the project's other Vercel addresses (branch alias,
     deployment URLs) sign in too;
   - `SSE_LONG_POLL_S=25` (quick tunnels do not stream server-sent events).

   Then run `docker compose up -d --build api worker`.
2. Start the tunnel. It points at the API only, not at the web UI:
   ```bash
   docker run -d --name ca-tunnel --network coding-agent_default --restart unless-stopped \
     cloudflare/cloudflared:latest tunnel --no-autoupdate --url http://api:8000
   docker logs ca-tunnel 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | head -1
   ```
   After about 30 s, `https://<tunnel>/api/v1/healthz` should answer 200.
3. Set the tunnel address on Vercel, then redeploy:
   ```bash
   vercel env add BACKEND_ORIGIN production --project <project> --value https://<tunnel> --force --yes
   vercel redeploy <last production deployment URL> --target production
   ```
   `scripts/vercel-tunnel.sh refresh` (Git Bash) does steps 2 and 3 in one go and checks production at the end. It
   redeploys the live production deployment, so local or unpushed changes are not shipped.
4. **The tunnel breaks and its address changes.**
   - Cloudflare deletes a quick tunnel when this PC sleeps or loses its network for a while.
   - The container keeps running but only logs `Unauthorized: Tunnel not found`. It never recovers on its own.
   - The Vercel site still loads, but every `/api/*` request answers 502.
   - A restart or reboot also gives a new address.
   - `scripts/vercel-tunnel.sh status` shows this. `scripts/vercel-tunnel.sh refresh` fixes it.
   - `scripts/vercel-tunnel.sh watch` repairs it without anyone noticing first. It checks every 60 s and runs
     `refresh` when cloudflared reports the tunnel deleted, or after 3 failed checks. After a sleep the site is back
     about 3 minutes after the PC wakes. It works only while it runs (a Git Bash window, or a task started at sign-in).
     `WATCH_DRY_RUN=1` only reports what it would do.
   - Seen on 2026-12-12, 12-13 and twice on 12-14, each time after the PC slept for an hour or more. Keeping the PC
     awake while it serves the site avoids it.
5. **Stop:** `docker rm -f ca-tunnel`. Set `SSE_LONG_POLL_S=0` again. The Vercel site cannot reach a backend until
   `BACKEND_ORIGIN` points at one again.

## Updating
- Server: `git pull`, then the same `up -d --build` command.
- Frontend: `vercel --prod` from `frontend/`. Or connect the GitHub repo in the Vercel dashboard (root directory
  `frontend`, env `BACKEND_ORIGIN`), so every push to `main` deploys.
