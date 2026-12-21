# ADR 0048: A free public site that does not need the owner's PC

- Status: accepted; the sandboxes moved from E2B to Vercel in ADR 0049
- Date: 2026-12-21
- Replaces from ADR 0047: the worker on the owner's PC, Render Postgres and Key Value, and paid models. Accounts, limits
  and the Render image stay. The PC worker still works as a variant (`docs/deploy.md`).
- Changes:
  - plan 4.1: the worker may run inside the API process;
  - plan 6: sandboxes may run at a hosting company (E2B) instead of the local Docker engine;
  - plan 5.2: an endpoint may be called without LiteLLM.

## Context
Owner decisions of 2026-12-21: the site must work while the PC is off, and it must be free.

- Render's free plan gives one web service with 512 MB of memory and a tenth of a CPU. Its containers get no Docker
  engine, so visitors' code cannot run there. A free background worker does not exist.
- Render's free Postgres is deleted after 30 days.
- No paid model fits "free". NVIDIA's free endpoints are for trials only. The owner has a Gemini key without billing.

## Decision
**One container on Render** (`deploy/render/`): Caddy, Next.js, the API with the worker inside it (`WORKER_IN_API`), and a
Redis without storage. Jobs, sessions and accounts are in Postgres, so nothing in Redis has to survive. When the worker
ends by itself, so does the API, and Render restarts the container.

**Postgres at Neon** (free, does not expire). The settings turn the address that Neon shows into one that works here: its
connection pooler breaks prepared statements and the migration lock, so the direct address is used.

**Sandboxes at E2B** (`SANDBOX_BACKEND=e2b`, `app/sandbox/hosted.py`). `HostedManager` has the interface of
`SandboxManager`; the rest of the app does not know which one it uses.
- One sandbox per project holds what the Docker volume holds. It is found by its label, so a restart of the site loses
  nothing. It pauses 2.5 to 5 minutes after the last command and is resumed by the next one.
- Sessions of one project share its sandbox, but not their `/tmp`, home folder and processes (`enter.sh`, a mount
  namespace per session). Commands run as `agent`, without any capability and without `sudo`.
- A push to GitHub runs as another user (`courier`), so code of the agent cannot read the token.
- Outgoing traffic is limited to package registries and git hosts (`config/sandbox-domains.txt`, the list of ADR 0047).
  No port of a sandbox is public.
- E2B allows 10 at once on its free plan. `SANDBOX_MAX_RUNNING=8`: the one unused longest is paused to make room.

**Models: Google's free Gemini tier** (`config/models.free.yaml`), called by a small client of our own
(`app/llm/direct.py`, `client: direct` in the registry).
- LiteLLM takes 245 MB. The rehearsal reached 511 of 512 MB in the first session, and loading it stopped the whole site
  for 45 s. Without it the peak is 276 MB. Every other setup still uses LiteLLM.
- Limits seen in Google's refusals: 15 requests a minute on 3.5 Flash-Lite; 5 a minute and 20 **a day** on the bigger
  models; refused calls count. The bigger models answered "high demand" to nearly every call. So every role that works
  in steps uses Flash-Lite. Reviews do so too since 2026-12-22: on the live site each one first waited two minutes for
  two silent bigger models. Only advice and rescue still try one bigger model first, once.
- A visitor gets 15 messages a day (`USER_MAX_TURNS_PER_DAY`) because the free requests are shared by everybody.

**Google's terms for the free tier** (checked 2026-12-21): Google may use what is sent to improve its products and people
may read it; it may not be offered in the EEA, Switzerland or the UK, or to people under 18. With `GEMINI_FREE_TIER=true`
the sign-up page says this and asks for a confirmation, and the API refuses sign-ups from those countries by
Cloudflare's `CF-IPCountry` header.

**Start time.** Free services sleep after 15 minutes without visitors, so each start is a visitor waiting. Measured with
Render's limits: 78 s at first, 33 s now. The Python files are compiled in the image; the migration and the API share one
process (`app/serve.py`); Caddy opens the port last, so a visitor sees Render's waiting page and not a broken site.

## Alternatives
- **Google Cloud Run, Fly.io, Oracle's free server.** They need a payment card, or a server to look after.
- **Commands inside the Render container.** Rejected in ADR 0047: next to the database password and other visitors' files.
- **LiteLLM loaded at the start.** 450 MB before the first visitor.
- **Gemini with billing.** Better models, no daily wall and no country rule, but not free. It is a change of settings:
  another `MODELS_CONFIG` and `GEMINI_FREE_TIER=false`.

## Consequences
- **Small capacity.** Fixing one line took 13 model calls. A few dozen small tasks a day for all visitors together is a
  fair guess; when the free requests are used up, the site says that every model is busy.
- **Weaker answers** than the local app: Flash-Lite does most of the work.
- **E2B's credit ends.** USD 100 once, about 750 hours of sandbox time. Then commands stop working, and nothing is charged.
- The data of the site is with Render, Neon, E2B and Google.
- No email check and no password reset, as in ADR 0047.
- A lost or deleted E2B sandbox takes the project's files with it. The app then says so and offers no way back; pushing to
  GitHub is the backup.
- Tests: `TEST_SANDBOX=e2b` runs the integration tests with `HostedManager` on local Docker (`tests/support/docker_e2b.py`).
