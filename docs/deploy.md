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
These are unverified Vercel behaviours (VERIFY), so check each one:
- Sign in at the Vercel address.
  - The API accepts state-changing requests only when their `Origin` is `APP_ORIGIN`, so this checks that Vercel
    passes the `Origin` header through.
  - It also checks that the cookie is set.
- Run a session and watch its events arrive live (SSE through the Vercel proxy).
  - If Vercel cuts long streams, the page reconnects and continues from the last event.
  - Note how often that happens.
- Upload a project zip. Vercel may limit the size of forwarded request bodies. The local limit is `MAX_UPLOAD_MB`.
  Note the largest zip that works.
- Only the production address can sign in, because `APP_ORIGIN` holds one origin. Preview deployments get other
  addresses and are refused.

## Updating
- Server: `git pull`, then the same `up -d --build` command.
- Frontend: `vercel --prod` from `frontend/`. Or connect the GitHub repo in the Vercel dashboard (root directory
  `frontend`, env `BACKEND_ORIGIN`), so every push to `main` deploys.
