# Deploy
Four ways to put the app on the internet:
- **A free public site** that anyone can sign up for and that does not need your computer (ADR 0048, ADR 0049): the next
  section.
- **The same site with the worker on your own computer** (ADR 0047), for your own model keys and Docker sandboxes.
- **Frontend on Vercel, backend on a Linux server** (ADR 0018), for you alone.
- **Temporary:** Vercel with the backend on this PC (ADR 0019).

# A free public site (ADR 0048, ADR 0049)
```
visitors ──https──> Render: website, API, worker, Redis (one free web service)
                       ├──> Neon: the database
                       ├──> Vercel Sandbox: runs the agent's commands and keeps the projects' files
                       ├──> Google Gemini, free tier: the models
                       └──> Anthropic Claude (optional, paid): plans, reviews and risky tasks
```

## 1. Accounts and keys
All four have a free plan. Put the values in `.env.deploy` in the project folder (git ignores it):

| Value | Where |
|---|---|
| `NEON_DATABASE_URL` | https://neon.com > new project, region **AWS US West 2 (Oregon)**, next to Render > Connect > connection string |
| `VERCEL_TOKEN` | https://vercel.com/account/settings/tokens > Create, with your team as its scope. It can change every project of that team, so give it an end date and keep it secret |
| `VERCEL_TEAM_ID` | https://vercel.com > your team > Settings > General > Team ID |
| `VERCEL_PROJECT_ID` | a project of that team > Settings > General > Project ID. The sandboxes belong to it; its website is not touched |
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey, in a project without billing |
| `SITE_ADMIN_EMAIL`, `SITE_ADMIN_PASSWORD` | your own account on the site. Use a new, strong password |
| `ANTHROPIC_API_KEY` (optional, paid) | https://platform.claude.com: make a workspace for the site alone, set its monthly spend limit, and create the key in it |

With the Neon CLI (`npm i -g neon`, `neon login`), an existing project is linked and its address saved without showing it:
```bash
neon link -y --org-id <org> --project-id <project> --no-env-pull --no-config   # writes .neon (ids only, git ignores it)
neon env pull --file .env.deploy -e DATABASE_URL_UNPOOLED                      # then rename the line to NEON_DATABASE_URL
```
Keep `--no-env-pull` on `neon link` and `neon checkout`: without it they write the online database's password into `.env`,
which every local container reads. For a test, use a branch (`neon branches create --name <name> --expires-at <time>`), not
`production`.

## 2. Make the sandbox template at Vercel
Once, and again after a change in `sandbox/`. It takes about half a minute:
```bash
docker compose build worker
docker compose run --rm --no-deps --env-from-file .env.deploy -v "$PWD/sandbox:/sandbox:ro" worker python -m app.sandbox.hosted_template /sandbox
```

## 3. Create the site
1. Push the branch `render-deploy` to GitHub.
2. In the Render dashboard: New > Blueprint, and choose the repository. `render.yaml` holds every setting; Render asks for
   the keys of step 1 (`DATABASE_URL` is Neon's address, `ADMIN_EMAIL` and `ADMIN_PASSWORD` are your account).
   For a web service that exists already: Settings > Branch `render-deploy`, Dockerfile Path
   `./deploy/render/Dockerfile`, Health Check Path `/api/v1/healthz`; then Environment > Add from .env, with every variable
   of `render.yaml`, and Manual Deploy.
3. After the deploy, `https://<your-site>/api/v1/status` says `"worker_online": true`.

## 4. Limits of the free plans (checked 2026-12-21)
| | Limit | What happens then |
|---|---|---|
| Render | sleeps after 15 minutes without visitors; 750 hours a month for all your free services | about a minute to wake up |
| Gemini | per model: 15 requests a minute and a daily limit on Flash-Lite, 5 a minute and 20 a day on the bigger ones. See https://aistudio.google.com/rate-limit | "Every model is busy", until midnight Pacific time at the latest |
| Vercel Sandbox | a month: 5 hours of computing, 420 GB-hours of memory, 5,000 starts, 20 GB of traffic out. 15 people with files at once, 1 GB each | the site stops running code a little earlier (`SANDBOX_MONTH_*`) and says so; every day some of it comes back. When a 16th person comes, files unused for 7 days are deleted, else that person has to wait. Nothing is charged |
| Neon | a month: 100 CU-hours (400 hours awake at the smallest size, fewer when it grows; an awake site keeps it awake) and 5 GB of traffic out (an idle site takes about 1 GB in 400 hours, measured from far away, so expect more next to Render); 1 GB of data | the site cannot reach its database until the next month; no data is lost |

Google's free tier may not serve people in the EEA, Switzerland or the UK, or under 18, and Google may use what visitors
send. The sign-up page says so. Keep `GEMINI_FREE_TIER=true` while the key has no billing.

Vercel's free plan is for personal, non-commercial use. A site that earns money needs its Pro plan.

## 5. Claude on the site (optional, ADR 0054)
With `ANTHROPIC_API_KEY` set on Render, Claude Sonnet 5.5 plans, reviews and does the risky tasks, and Claude Haiku 5.5
the small ones the free models cannot do; the rest stays on free Gemini. Without the key, Gemini does everything.

Every Claude call costs you money. To turn it on, set all three on Render's Environment page, then deploy:
- `ANTHROPIC_API_KEY`: in the Anthropic Console, make a **workspace for this site alone**, set the workspace's
  **monthly spend limit** (spend limits are per workspace, not per key), and create the key in that workspace. That
  limit is the last guard, outside the site.
- `USER_MONTHLY_BUDGET_USD=0.50`: what one visitor's sessions may cost a month. Yours have no such limit.
- `MONTHLY_BUDGET_USD=10`: the whole site, you included.

A service made by hand (section 3) does not read render.yaml: without the last two the limits are the app's defaults,
$1.00 a visitor and $100 for the site. They are also at the end of `.env.render-site`.

When a budget is used up, Auto and Frontier only sessions stop and say so; "Open only" reaches the free models only, so it
goes on. The model client checks the budgets again right before every paid call and refuses it once one is used up,
and a Claude call that breaks off (Stop, a timeout) is still counted. The sign-up page tells visitors that some steps go
to Anthropic. The SDK takes about 70 MB of the 512 MB; it is loaded in the background at start.

## 6. Look after it
- **Close sign-up:** set `SIGNUP_ENABLED=false` on Render. People who have an account keep it.
- **Stop the agent:** delete the token at Vercel, or suspend the service on Render.
- **Fewer or more messages per visitor:** `USER_MAX_TURNS_PER_DAY`. **Computing time:** `USER_DAY_CPU_MINUTES`.
- **See what the sandboxes use:** Vercel > your team > Usage. The site's own record is the table `sandbox_runs`.
- **Update:** push to `render-deploy`, then Manual Deploy on Render.

# The same site with the worker on your computer (ADR 0047)
For your own model keys and Docker sandboxes. **The agent works only while your computer is on and awake**, and visitors'
code runs on it, in locked-down containers. On Render set `WORKER_IN_API=false`, `SANDBOX_BACKEND=docker`,
`MODELS_CONFIG=/app/config/models.yaml`, `GEMINI_FREE_TIER=false`, `ALLOW_TRIAL_ENDPOINTS=false` and `UPLOAD_DIR_MAX_MB=300`,
and a `REDIS_URL` that both machines can reach (a Render Key Value, with your address allowed).

1. Copy `deploy/render/worker.env.example` to `.env.render` in the project folder and fill in the first four values.
   The file says where each one is. Never commit it.
2. Start it (the sandbox image must exist: `docker compose --profile build build sandbox`):
   ```bash
   docker compose -f deploy/docker-compose.render-worker.yml up -d --build
   ```
3. Sign in with the admin account and save a paid model key under Settings > Providers.
4. Keep the PC awake: Windows Settings > System > Power > never sleep when plugged in.
- **Stop visitors' code at once:** `docker compose -f deploy/docker-compose.render-worker.yml down`. The site stays up
  and says that the agent is offline.
- **See what sandboxes connect to:** `docker compose -f deploy/docker-compose.render-worker.yml logs egress`.

# Frontend on Vercel, backend on a server (ADR 0018)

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
