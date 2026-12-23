# Build progress

Source of truth: `project_development_plan.md`. This log says where the build stands so any agent can continue.

## Current state (2026-12-09)
- **M0 to M8 done; M9 done in demo mode** (acceptance checks passed, see log). The real M9 run (hybrid vs
  frontier_only, about USD 15) waits for a frontier key and the owner's approval. **Next milestone: M10.**
- The stack runs **live** (`LLM_MODE=live` in `.env`, owner's choice 2026-12-09) with the owner's NVIDIA key. The
  NIM smoke tests passed. OpenAI's key has no credits, and there is no Anthropic key, so the frontier roles fall
  back to open models with a warning (see open questions).
- Browser tests switch the api and worker to demo mode and back again: use `scripts/dev.sh e2e [args]`.
- Docker Desktop's engine crashed during the first `docker compose build` (drive C: had ~3.5 GB free; Docker's data
  disk lived on C:). **Resolved 2026-12-08: Docker's data disk now lives on E:** (owner's choice), see below.

- **Progress-based escalation (owner request, ADR 0012, 2026-12-09, uncommitted):**
  - new `agent/progress.py`, `agent/envcheck.py` and `agent/judge.py`, plus `prompts/judge.md`;
  - `escalation.assess` / `apply_judge`, a new `judge` role in `models.yaml`, and a new event `task.assessment`;
  - tests:
    - unit: `tests/unit/test_progress_escalation.py` (38 tests);
    - integration (real sandbox, FakeModel): 3 new scenarios in `test_m7_scenarios.py`, with scripts
      `m7_churn` (stalled → E2), `m7_envfix` (missing package → one ENV retry) and `m7_judge` (changed → judge →
      escalate).
  - The judge's prompt includes the user request, capped at 1,500 characters (`JUDGE_REQUEST_CHARS`).
  - Full suite on a quiet stack: **340 passed, 1 skipped, 12 deselected (386 s)**; ruff, format and mypy (94 files)
    clean.
  - `test_stop_then_retry_with_rescue_model` failed once in an earlier full run and passed alone and in the final run.
    It may be timing-flaky.
  - Two full suites at once on the shared `coding_agent_test` db hang each other. Run one at a time, with
    `docker compose run --rm --no-deps`.

- **Token and frontier cost reductions (owner request, ADR 0013, 2026-12-11, uncommitted):**
  - Built from `docs/lean-token-design.md`: phases A to C and levers F1 to F8. See the log entry below.
  - Tests: new `tests/unit/test_lean_tokens.py` (20 tests) and 3 new M7 scenarios (advisor, restart, fresh retry); full suite 361 passed, 2 failed (both pass alone; see the log).
  - Not built: F9 and F10 (they need evaluation data and a new approval UI).

- **Planner context and budget (owner request, ADR 0014, 2026-12-11, uncommitted):**
  - The planner's repo map lists the files that match the request first. Its old reads are hidden (it keeps 5).
    It reads in batches and writes notes. Near its budget it gets a wrap-up note instead of a hard stop.
  - Cache reads count at a tenth in every run's token budget.
  - Tests: see the log entry below.

- **Live check on a real repository (owner request, ADR 0015, 2026-12-11, uncommitted):**
  - pallets/click with a real upstream bug and its tests as hidden tests, on the free NVIDIA models (`open_only`).
  - Run 1: the code was right (hidden 9/9, click's suite passed), but every executor hit the 80k token budget, so the
    task failed without verification or regression tests.
  - Five fixes (D1 to D5), then run 2: **task passed with setup, lint and tests verified, 7 regression tests written,
    hidden 9/9, click's suite 2,667 passed, USD 0**.
  - The Anthropic key the owner gave is rejected (401 "invalid x-api-key"), so no Claude run yet. D3 (the thinking
    block retry) is VERIFY until one runs.

- **Logic check after the verifier (owner request, ADR 0016, 2026-12-11, uncommitted):**
  - After the tests pass, a checker model writes a contract from the request only, then up to 3 property-based tests
    that try to break the change. Confirmed violations go back to the executor as failing tests.
  - Each checker call has a time limit.
  - Tests: unit tests, 3 scripted integration scenarios, full suite. A live check on the free NVIDIA models caught
    both planted bugs. See the log entry below.

- **Spare keys for one host (owner request, ADR 0017, 2026-12-11, uncommitted):**
  - The five NIM endpoints use `NVIDIA_API_KEY` and then `NVIDIA_API_KEY_2` and `_3`.
  - A 429, 401/403 or "no credits" moves the call to the next key at once.
  - All three keys checked live.

- **Deploy: frontend on Vercel, backend on a Docker server (owner request, ADR 0018, 2026-12-11):**
  - `frontend/next.config.ts` forwards `/api/*` to `BACKEND_ORIGIN`. The server uses
    `deploy/docker-compose.server.yml` and `deploy/Caddyfile.server`. The guide is `docs/deploy.md`.
  - **Live since 2026-12-11** on the Vercel project `hybrid-agent`. The addresses are listed by `vercel alias ls`; they
    are kept out of the public repo.
  - There is no server yet, so the backend runs **temporarily on this PC** (ADR 0019):
    - the `ca-tunnel` container (Cloudflare quick tunnel to `api:8000`);
    - `SSE_LONG_POLL_S=25`, and `APP_ORIGIN` lists localhost and the Vercel addresses.
  - The tunnel address is in Vercel's `BACKEND_ORIGIN` only, not in the repo. The tunnel dies when this PC sleeps
    (Vercel then answers 502 on `/api/*`), and the address changes on every restart: run
    `scripts/vercel-tunnel.sh refresh` (2026-12-14 entry below).
  - Stop the tunnel when the demo or test is over (it exposes sign-in, and the worker controls this PC's Docker).

- **Push to GitHub and folder upload (owner request, ADR 0020, 2026-12-11):**
  - Push: the Changes tab and the session menu have "Push to GitHub". It commits the session's work and pushes its
    branch (never forced) with a token from the form or `GITHUB_TOKEN`. On GitHub it links to "open a pull request".
  - Folder upload: "Folder or zip" picks a folder, which the browser zips.
  - The home page always shows "Add a project".

- **Claude checked live (2026-12-11):** the `.env` key is now valid. Haiku, Sonnet and Opus 5.5 did a tool-call
  round trip through the app's client; the Sonnet prompt cache works. USD 0.025.

- **QA pass (2026-12-13, ADR 0026 and 0027):** more than 40 bugs were fixed across the backend, frontend, LLM layer and
  sandbox, each with tests. `read_file` no longer drops the middle of a file. `/test`, `/review` and `/compact` work.
  Resume after a Stop continues the work. Nemotron 3.5 Super VL (free on NIM) was added, and a NIM host outage now
  moves to the next model. A live check made the requested change correctly at $0. See the log entry of that date
  for the list, the test results and the open items.
- **Cost ladder (2026-12-13, ADR 0028):** small tasks go free open model → Claude Haiku → Sonnet. A small task whose
  free models are rate-limited now costs under 1 cent (live: $0.004 and $0.007). Report:
  `docs/reports/2026-12-13-cost-ladder.md`.
- **Repository-aware intake (2026-12-13, ADR 0029):** after the triage, a code search in the sandbox and a cheap
  open model (`intake_analyst`) read the matching code; code checks the answer (files, risks, plan) against the
  repository. On the 10 evaluation tasks it named the files of each reference solution, at $0 for the analysis.
  `INTAKE_ANALYSIS=auto|always|off`.
- **No plan for small tasks (2026-12-13, ADR 0030):** a small task (at most 3 files; not hard, cross-module, risky
  or a new project) runs as one task with no planner run, even when the intake asked for a plan. Plan mode still
  plans. Setting `skip_plan_small_tasks` in `routing.yaml`.

## Milestone checklist
- [x] M0 Bootstrap
- [x] M1 Data, auth, projects API
- [x] M2 Sandbox and workspaces
- [x] M3 LLM layer and registry (live smoke tests open until a key is set)
- [x] M4 Agent loop and tools
- [x] M5 Session flow and streaming
- [x] M6 Frontend core
- [x] M7 Planner, tasks, verifier, router, escalation, review
- [x] M8 Cost, usage, models and routing UI (plus General chat, owner request)
- [x] M9 Evaluation harness v1 (demo-mode acceptance; the real run needs a frontier key and approval)
- [ ] M10 Hardening and docs

## Open questions for the owner
- Frontier models: `ANTHROPIC_API_KEY` in `.env` is valid since 2026-12-11. It sees Opus 5.5, Sonnet 5.5, Haiku 5.5
  and Fable 5.2. The OpenAI account still returns `insufficient_quota`.
- Vercel backend: the tunnel from this PC is a stopgap (ADR 0019). It breaks whenever the PC sleeps (seen 2026-12-12
  and 2026-12-13). For lasting use, choose either a Linux server for ADR 0018, or a named Cloudflare tunnel, which
  needs a Cloudflare account and a domain and gives a fixed address. Still VERIFY: the largest upload Vercel forwards.
- Vercel deploys every push to `main` (GitHub is connected to the project). `main` was pushed on 2026-12-14 at the
  owner's request; production then served `10e2799` (all pages 200, API checks as in the 2026-12-14 entry).
- NVIDIA keys were pasted into the chat (2026-12-09, 2026-12-11 and 2026-12-13), so rotating them at
  build.nvidia.com is recommended.
- Optional: delete the old, unused Docker data disk on C:
  (`%LOCALAPPDATA%\Docker\wsl\disk\docker_data.vhdx`, 17 GB) to free space. The agent was not permitted to delete it.

## Docker data disk moved to E: (resolved)
- Final steps: owner ended Docker Desktop in Task Manager; agent ran `wsl --shutdown`, copied the data disk to
  `E:\DockerDesktop\wsl\disk\docker_data.vhdx` (exclusive lock during copy, sizes equal: 18,249,416,704 bytes),
  backed up `%APPDATA%\Docker\settings-store.json` to `settings-store.json.bak-20261208`, added
  `"CustomWslDistroDir": "E:\\DockerDesktop\\wsl"`, started Docker Desktop.
- Verified: the E: disk is in use and the C: copy is not; Docker created `E:\DockerDesktop\wsl\main\ext4.vhdx`;
  all existing images, volumes and other projects' containers are present and running.
- History of the attempt:
   - Docker Desktop 4.75.0 keeps the WSL data disk at `vm.resources.wslDataFolder` (API) =
     `CustomWslDistroDir` (settings-store.json), default `%LOCALAPPDATA%\Docker\wsl`.
   - Asked Docker Desktop's own backend API to move it to `E:\DockerDesktop\wsl` (same call as the Settings screen).
     It failed: `rename ...docker_data.vhdx E:\DockerDesktop\wsl\disk\docker_data.vhdx: The process cannot access
     the file` (the crashed VM still held the file). Docker rolled the setting back to C:. A retry hung because the
     engine is stuck in "starting". The 17 GB data disk is intact on C:; `E:\DockerDesktop\wsl\disk` is empty.
   - Force-closing Docker Desktop was refused by the permission check. Needs the owner to quit Docker Desktop
     (tray icon > Quit), then either use Settings > Resources > Advanced > Disk image location = `E:\DockerDesktop\wsl`,
     or let the agent run: `wsl --shutdown`, copy the vhdx to E:, set `CustomWslDistroDir`, start, verify, then delete
     the old copy on C:.

## Environment (checked 2026-12-08)
| Item | Value |
| --- | --- |
| OS | Windows 11, Docker Desktop (WSL2 backend), 12 CPUs, ~8 GB RAM for Docker |
| Docker | client and server 29.5.2, Compose v5.1.3 |
| Git | 2.47.1 (core.autocrlf=true globally; `.gitattributes` forces LF for everything except `*.ps1`) |
| Port | 3400 free (other projects on this machine use 3000, 8080, 5434, 7474, 7687; left untouched) |

## Versions chosen (current stable at build time; exact pins in `backend/uv.lock`, `frontend/package-lock.json`)
| Area | Version |
| --- | --- |
| Python image | `python:3.15-slim` (3.15.2). All backend dependencies install on 3.15 (checked with `uv sync`). |
| uv | 0.13.13 |
| Node image | `node:26-slim` (26.14.0, current LTS) |
| PostgreSQL | `postgres:19` (19.0); data volume mounted at `/var/lib/postgresql` as 18+ images expect |
| Redis | `redis:8-alpine` (8.12.1), no persistence (holds only transient data) |
| Caddy | `caddy:2` (2.11.9) |
| Backend libs | fastapi 0.165.2, uvicorn 0.56.0, sqlalchemy 2.1.10, asyncpg 0.32.0, alembic 1.20.1, pydantic 2.14.4, pydantic-settings 2.16.4, litellm 1.112.2, docker 7.2.0, redis 8.2.0, structlog 26.1.0, argon2-cffi 25.1.0, pyjwt 2.15.1, cryptography 51.0.1 (ADR 0021) |
| Backend dev | pytest 9.2.0, pytest-asyncio 1.5.0, pytest-cov 7.1.0, respx 0.23.1, ruff 0.17.6, mypy 2.4.1 |
| Frontend | next 16.5.1, react 19.3.1, tailwindcss 4.3.3, shadcn 4.24.1 (Radix base, Nova preset), TanStack Query 5.108.6, zustand 5.1.0, Monaco react 4.7.0, xterm 6.0.0, recharts 3.11.3, vitest 5.1.2, Playwright 1.65.2, @axe-core/playwright 4.14.1 |
| TypeScript | 5.9.3, as chosen by create-next-app 16.5.1. TypeScript 7.0.2 is the newest release, but the generated ESLint/Next toolchain pins `^5`; kept for compatibility. |
| @types/node | raised from the scaffold's `^20` to `^26` (matches the Node 26 runtime; vitest 5 needs >= 22) |

## Notes for the next agent
- Token optimisation (ADR 0010, plan 5.12): output filtering, tokenizer estimates, per-role limits, response cache
  (one-shot calls only), running session summary, optional Ollama model, wasted-token KPIs in `GET /usage`.
- Sandbox (M2): only the worker talks to Docker (`app/sandbox/manager.py`). Session containers keep `/workspace` as
  their workdir and every exec passes the worktree as its own workdir: Docker would create a missing workdir as root,
  and the worktree only exists after `git worktree add`. Commands run as `bash -lc` in their own process group
  (`set -m` wrapper writes the group id to `/tmp/ca-exec-<key>.pid`); `kill()` sends TERM then KILL to the group.
- The API has no Docker socket (plan 4.1). The file, tree, diff and terminal endpoints (M5/M6) must reach the
  sandbox through the worker (done in M6: Redis request/reply channel, ADR 0005).
- Backend tests run in the **worker** service (`scripts/dev.sh test`): it has the Docker socket the `docker` tests
  need. In the api service those tests are skipped, not failed.
- Next.js 16.5 differs from older versions (see `frontend/AGENTS.md` and the docs in
  `node_modules/next/dist/docs/`). `cacheComponents` and `partialPrefetching` are on. All app data is loaded in the
  browser (TanStack Query), so pages are client components; route params come from `useParams()`.
- Theme: an inline script in `<head>` sets `dark`/`light` on `<html>` before paint (no flash).
- Design tokens: `frontend/src/styles/tokens.css` uses the plan's variable names. Because shadcn's `accent` means a
  subtle hover fill, Tailwind's `accent` utility maps to `--surface-2` and the brand colour is `primary` (`--accent`).
- `node_modules` lives in Docker volumes (`ca_frontend_node_modules` for one-off tool runs, `ca_web_node_modules` for
  the dev override), never in the project folder.
- Git import tokens are passed through Redis (no persistence, 10-minute TTL, read with GETDEL), never written to the
  database (plan: "held only in memory during the clone").
- LLM layer (M3): `app/llm/client.py` is the only place that calls LiteLLM. One `complete()` call = one model call
  with retries and endpoint fallback; the agent loop (M4) owns the conversation. Pass `pin_model` inside a run: a
  model change must start a new run with a handoff (plan 5.1). Fake mode (`LLM_MODE=fake`) uses
  `app/llm/fake_scripts/*.yaml`; a script is picked by `match` against the first user request.
- Agent (M4): `app/agent/runner.py::run_executor` runs one executor run (model pinned for the whole run) and returns
  an `Outcome`; the orchestrator decides what happens next (M5 session turns, M7 verify/escalate). Events go through
  `app/events/writer.py` (`EventWriter`: per-session seq from `sessions.last_seq`, stored then published on Redis
  `session:<id>`; payloads are checked against `EVENT_FIELDS`). The tool runtime takes an `approve` hook for policy
  "ask" commands (refused until M5 connects it) and a `cancel` event (the stop button kills the process group).
- Sessions (M5): `app/api/sessions.py` (CRUD, messages, stop, resume, SSE, transcript, approvals) and
  `app/agent/session_turn.py` (job `run_session_turn`: sandbox + worktree, title, intake, ask run or one task,
  summary). `app/agent/control.py` holds the stop flag (`cancel:<session_id>`) and the approval gate. The planner path
  goes where `_turn()` says "M7". ADR 0004 lists the decisions (resume semantics, busy rule, SSE details).
- Demo scripts with a `match` must not anchor with `^`: the intake prompt starts with a project header, so the user's
  text is not at the start of the request.
- Test scenarios use `[fake:<name>]` in the task text and scripts from `backend/tests/fixtures/fake_scripts/`. The
  sandbox image has no pytest: scenario projects use `python -m unittest` via `.agent/agent.yaml`.
- Docker Compose reads `KEY=   # comment` as the value `# comment`. Keep comments for empty values on their own line;
  `app.core.settings.env_value()` treats such values as unset (ADR 0002).
- `LITELLM_LOCAL_MODEL_COST_MAP=True` is set in the backend image so LiteLLM never downloads its price table.
- In compose, only `api` builds the backend image; `worker` reuses it (`build: !reset null`). Building it twice in
  parallel doubled time and memory.

- Workspace panel (M6): the API reaches the sandbox through a Redis request/reply channel to the worker
  (`app/rpc.py`, ops in `app/sandbox/session_ops.py`; ADR 0005). `create_worktree` is serialised per session
  (`_worktree_lock`) and waits for a worktree another process is creating: the turn and a files RPC raced on
  `git worktree add` ("cannot lock ref").
- Frontend data flow (M6, ADR 0006): the session page replays SSE from seq 0 (`lib/sse/use-session-events.ts`, fetch +
  `SSEParser`, backoff, 5 failures -> banner) into `lib/transcript/reducer.ts`; UI state is a persisted zustand store
  (`skipHydration`, rehydrated in the shell). `AppShell` renders a skeleton until hydrated (avoids hydration mismatches).
- Monaco is served from `/monaco/vs` (`scripts/copy-monaco.mjs` runs before dev and build); ESLint ignores that folder.
- Dev server (`docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --no-deps web`): Turbopack does not
  see host edits through the Windows bind mount; run `... restart web` after editing.
- e2e (Playwright container, profile `e2e`): `docker compose --profile e2e run --rm --no-deps e2e npx playwright test`.
  The API's CSRF check needs `Origin: http://localhost:3400`, so `global-setup.ts` forwards `localhost:3400` inside the
  container to `proxy:80` and logs in with `ADMIN_EMAIL`/`ADMIN_PASSWORD` from `.env`. Screenshots go to
  `SCREENSHOT_DIR` (`/screenshots` = `docs/screenshots`; use `-e SCREENSHOT_DIR=test-results/shots` for scratch runs).
- e2e projects are named `Test: <label> (<time>)`; `global-setup.ts` deletes the ones made during the run (set
  `E2E_KEEP=1` to keep them). Logs: Playwright clears `test-results`, so write run logs elsewhere.
- Routing overrides (M8, ADR 0008): table `settings`, key `routing`, only the differences from the YAML files
  (`app/registry/overrides.py`). They are applied per turn in `SessionTurn._load`.
- General chat (M8): a hidden project per user with `settings.kind = "chat"` (`POST /projects/chat`); its turns
  always use the ask loop.
- `LLM_MODE` in compose is `${LLM_MODE:-fake}`, so a shell value overrides `.env`. `scripts/dev.sh e2e` uses it.
- Orchestrator (M7, ADR 0007): `app/agent/orchestrator.py::TaskRunner.run_task` is the per-task loop (route, run,
  verify, review, reflect, escalate, switch, replan, stop). Plans: `app/agent/plans.py`, API `app/api/plans.py`.
  Plan tasks run inside `run_session_turn` (`plan_id` / `retry_task_id` in the payload). A stopped task becomes a
  `task_failed` approval (retry / skip / stop).
- The verifier runs the project's `setup` once per sandbox start. On the FastAPI template that is
  `pip install -e ".[dev]"` (network, about 45 s), so the first task of a session is slow; e2e waits up to 180 s.
- FakeModel scripts can answer per planned task with `<role>@<task key>`; `write_file` on an existing file needs a
  `read_file` first (tool rule), so demo scripts must read before they overwrite.

## Log
### 2026-12-08: M0 started
- Read the plan in full, AGENTS.md, research section 0. No `docs/progress.md` existed: started at M0.
- `git init -b main`; `.gitignore`, `.gitattributes`.
- Backend skeleton: settings, JSON logging with secret redaction, `/api/v1/healthz`, `/api/v1/readyz` (db, redis,
  migrations), Alembic (async, advisory lock), worker loop.
- Frontend: create-next-app 16.5.1 (TS, Tailwind, App Router, `src/`), shadcn init (Radix), Radix Colors tokens,
  Geist fonts (`geist` package, no network at build), light/dark toggle.
- Compose (proxy, web, api, worker, db, redis, sandbox build profile), dev override, `scripts/dev.ps1`, `scripts/dev.sh`
  (`init` generates `APP_SECRET_KEY`, `POSTGRES_PASSWORD`, `ADMIN_PASSWORD` without printing them), `Makefile`,
  smoke scripts.
- `.env` created with `scripts/dev.ps1 init`; `LLM_MODE=fake` for development. `docker compose config` parses
  inline comments in `.env` correctly.
- First `docker compose build` crashed the Docker engine (disk space on C:, see above).
- M1 code written ahead while waiting: all tables (plan 4.4), auth (argon2, JWT cookie, CSRF origin check, login rate
  limit), error format, request IDs, keyset pagination, Postgres job queue with janitor, projects endpoints, worker
  slots with heartbeats, tests (unit + integration). Not yet run.

### 2026-12-08: M0 and M1 acceptance
Commands run (from the project root) and results:
- `docker compose build api` then `docker compose build web` (one at a time): both built. Backend image 1.69 GB
  (includes dev tools for tests; slimming is an M10 item).
- Initial migration generated with `alembic revision --autogenerate` against an empty database, then
  `CREATE EXTENSION IF NOT EXISTS pg_trgm` added before the trigram index (`backend/alembic/versions/0001_initial_schema.py`).
- `docker compose up -d --build` -> `docker compose ps`: api, db, proxy, redis, web, worker all `healthy`
  (healthchecks added for proxy (wget /api/v1/healthz) and worker (liveness file touched every 10 s)).
- `scripts/smoke.sh`: `GET /api/v1/healthz` -> `{"status":"ok"}`; `GET /api/v1/readyz` ->
  `{"status":"ok","db":"45ae5a606de4","redis":"ok"}`; `GET /` -> 200 with "What do you want to build?" and the
  theme script.
- Backend: `ruff check .` -> All checks passed; `ruff format --check .` -> 35 files already formatted;
  `mypy` (strict, app/) -> Success: no issues found in 27 source files.
- Frontend: `npm run lint` (ESLint 10) -> no findings; `npm run typecheck` (`tsc --noEmit`) -> no errors.
- `pytest -q` -> 30 passed in 6.85 s. Covers M1 acceptance: auth (good and bad login, cookie flags, logout, CSRF
  origin check, login rate limit 10/min), error format, request IDs, pagination (3 pages, no duplicates, limit cap),
  projects CRUD with delete confirmation, git token never stored in the database, job claim with 20 concurrent
  claimers (60 jobs, no double claim), retries with backoff, idempotency keys, janitor marks stale jobs and sessions
  `interrupted`, `alembic upgrade head` on an empty database (run by the test fixture), OpenAPI loads.
- `docker compose -f docker-compose.yml -f docker-compose.dev.yml config -q` -> valid.

Running checks against the source without rebuilding (used during development):
`docker compose run --rm --no-deps -v "<abs path>/backend:/app" api sh -c "ruff check . && mypy && pytest -q"`
(on Git Bash prefix with `MSYS_NO_PATHCONV=1` and use `$(pwd -W)`). Frontend one-off checks:
`docker run --rm -v "<abs>/frontend:/app" -v ca_frontend_node_modules:/app/node_modules -v /app/.next -w /app node:26-slim npm run lint`.

Notes:
- M0 and M1 are one commit: M1's code was written while Docker was down, before M0's checks could run.
- ruff: E501 (line length) is left to the formatter; long strings are allowed.

### 2026-12-08: M2 Sandbox and workspaces
Spike (plan section 6), on Windows 11 + Docker Desktop 4.75.0 (WSL2), run from the worker container through
`/var/run/docker.sock`:
- the worker creates sandbox containers with a named-volume mount (`ca_ws_<project>` at `/workspace`): works
- two sandboxes mount the same project volume at the same time and see each other's writes under `/workspace`: works
- inside the sandbox: uid 1000 (`agent`), `CapEff` 0, no sudo, `/tmp` tmpfs, `no-new-privileges`, pids limit 512
- macOS and Linux hosts were not available on this machine: not tested (open item for the owner, low risk: same
  Docker API and Linux containers).

Built:
- `sandbox/Dockerfile` (python:3.15-slim + Node 26 LTS from `node:26-slim`, git, ripgrep, universal-ctags, jq,
  build-essential, uv, corepack; user `agent` uid 1000; 993 MB) and `sandbox/agent-tools/`: `fileops.py` (path
  safety via realpath, symlink escapes rejected, CRLF and BOM kept, read-before-edit sha256, secret files refused,
  `snapshot` for detection), `repomap.py` (ctags), `testreport.py` (JUnit XML), `safeunzip.py` (zip-slip safe,
  skips `.git`/`node_modules`/venvs, size cap, strips a single top folder), `askpass.sh` (one-time token).
- `app/sandbox/manager.py`: volumes, containers (limits from env, `cap_drop ALL`, `no-new-privileges`, `init`),
  exec, exec with stdin (hijacked socket) for fileops, streaming exec with process-group kill and timeout, idle stop
  (worker loop every 60 s), janitor at worker start (removes import containers and session containers whose session
  is gone).
- `app/sandbox/workspace.py`: imports (git over https with GIT_ASKPASS, zip, templates blank/pylib/fastapi/nextjs),
  worktree per session on `agent/<short_id>`, checkpoint commits (`Coding Agent <agent@local>`), undo (reset --hard +
  clean), revert one file, changes vs base (tracked + untracked, additions/deletions), original/modified file
  versions, merge `--no-ff` with conflict abort (`MergeConflict` with the file list).
- `app/sandbox/detect.py` (plan 5.10: agent.yaml > detection; settings override), `policy.py` (plan 12),
  `output.py` (first 2,000 + last 8,000 characters with the omitted marker).
- Real `import_project` (deterministic failures mark the project `failed` with a readable reason and are not retried;
  transient errors retry and keep the uploaded zip) and `delete_project_volume` handlers.

Acceptance (commands and results):
- `docker compose --profile build build sandbox` -> built.
- `docker compose run --rm --no-deps -v <backend>:/app worker sh -c "ruff check . && mypy && pytest -q"` ->
  All checks passed; mypy: no issues in 34 files; **99 passed in 45 s** (14 `docker` tests included).
- `docker` tests (`tests/integration/test_sandbox.py`): public repo import (octocat/Hello-World), bad URL fails with
  `clone_failed`, zip import (junk skipped, top folder stripped, one commit), template import, session worktree,
  `bash` streaming (chunks arrive over time, exit code 3 kept, stderr separate), timeout kills the command,
  **kill stops `sleep 100 & sleep 100` in 1.97 s for the whole test (both processes gone)**, CRLF file stays CRLF after
  `str_replace` and a stale hash is refused, path escapes (`../`, absolute, symlink to `/etc/passwd`, write outside)
  rejected, two sessions isolated (separate containers, branches and files, both running on one volume),
  checkpoint/changes/undo/revert/merge, merge conflict returns `["README.md"]` and leaves main unchanged, worktree
  removal and janitor, the import job handler marks a project `ready` with detected commands.
- Policy unit tests: 46 cases (allow, deny, ask) pass.
- Live stack (rebuilt image, through the proxy): created a `fastapi` template project -> `ready`, python detected,
  test command found; public git project -> `ready` (branch `master`); bad git URL -> `failed` with a readable
  message; deleting all three removed their volumes; no sandbox containers left (`docker ps -a --filter
  label=ca.kind` empty).


### 2026-12-08: M3 LLM layer and registry
Built:
- `backend/config/models.yaml` and `routing.yaml` with JSON schemas (`config/schemas/`, generated by
  `python -m app.registry.schema`; a unit test fails when they are stale). Pydantic validation rejects unknown models
  in bindings, duplicate endpoint IDs, a `hybrid` profile that misses a role, and routing without a catch-all rule.
- `app/registry/`: endpoint selection (plan 5.2: key present, healthy, not `missing`, confidential mode, trial
  switch; frontier roles fall back to the best open model with a warning), health table helpers (unhealthy for
  5 minutes), discovery via `GET /v1/models` for NIM, DeepInfra and OpenRouter (no chat calls).
- `app/router/engine.py`: rules R1 to R6 and R9 from `routing.yaml`, first match wins, with a readable reason.
- `app/llm/`: `ModelClient` over LiteLLM 1.112.2 (streaming, tool calls, `cache_control` on the system and project
  context messages for Anthropic, tools sorted by name, `tool_choice` auto), usage normalisation, cost at registry
  prices plus list cost (trial endpoints) and reference cost (Opus 5.5), retries 1/2/4/8/16 s with jitter then the
  next endpoint, Redis token bucket per endpoint, budgets (run, task, session, month), `llm_calls` records,
  FakeModel with YAML scripts (error injection and broken tool calls for tests).
- ADR 0002: registry changes after VERIFY, the OpenAI-SDK retry switch, and the `.env` inline-comment fix.

VERIFY results (checked 2026-12-08; sources: Anthropic's model reference (cached 2026-11-03) and OpenRouter's
mirror; `GET https://openrouter.ai/api/v1/models`; `GET https://api.deepinfra.com/v1/openai/models`;
`GET https://integrate.api.nvidia.com/v1/models`). Prices are USD per 1M tokens: input / cache read / cache write /
output.

| Model | LiteLLM ID | Price | Context | Notes |
|---|---|---|---|---|
| Claude Opus 5.5 | `anthropic/claude-opus-5-5` | 4 / 0.20 / 5 / 20 | 1M, 128K out | plan had cache read 0.40 |
| Claude Sonnet 5.5 | `anthropic/claude-sonnet-5-5` | 2 / 0.10 / 2.50 / 10 | 1M, 128K out | plan had cache read 0.20 |
| Claude Haiku 5.5 | `anthropic/claude-haiku-5-5` | 0.10 / 0.01 / 0.125 / 0.50 (above 100K prompt: 0.50 / 0.05 / 0.625 / 2.50) | 1M | |
| Claude Fable 5.2 | `anthropic/claude-fable-5-2` | 8 / 0.20 / 10 / 40 | 1M | rescue only |
| GPT-5.5 | `openai/gpt-5.5` | 5 / 0.50 / 0 / 30 | 1.05M | |
| Gemini 3.5 Flash | `gemini/gemini-3.5-flash` | 1.5 / 0.15 / 0 / 9 | | free tier trains on data |
| DeepSeek V4.1 Flash | DeepInfra / OpenRouter | 0.20 / 0.006 / 0 / 0.60 (DeepInfra); 0.0503 / 0.018 / 0 / 0.48 (OpenRouter) | | not on NIM |
| MiniMax M3 | OpenRouter / DeepInfra | 0.30 / 0.06 / 0 / 1.20; 0.28 / 0.056 / 0 / 1.10 | | |
| GLM-5.3 | DeepInfra | 0.90 / 0.20 / 0 / 4.0 | | not on NIM |
| GLM-5.3 Flash | NIM (trial) / DeepInfra | 0.15 / 0.03 / 0 / 0.50 | | |
| Kimi K3.1 Pro | NIM (trial) / DeepInfra | 2.0 / 0.2 / 0 / 10 | | Kimi K3 is not on NIM |
| Nemotron 3.5 Lightning | NIM (trial) / DeepInfra | 0.06 / 0.03 / 0 / 0.16 | | |
| Nemotron 3 Ultra | NIM (trial) / DeepInfra | 0.50 / 0.10 / 0 / 2.20 | | |
| MiniMax M3.1 Flash | NIM (trial) / OpenRouter | 0.15 / 0.015 / 0 / 0.60 | | |

Behaviour checked:
- Anthropic: `input_tokens` excludes cached tokens; forced `tool_choice` returns 400 on Opus 5.5, Sonnet 5.5 and Fable
  5.2 (the client always sends `auto`); sampling parameters are not accepted; thinking blocks must be sent back
  unchanged (M4 compaction must not edit them); the minimum cacheable prefix is 512 tokens.
- LiteLLM 1.112.2: `prompt_tokens` includes cache reads and writes for every provider, `completion_tokens` includes
  reasoning tokens (`normalize_usage` splits them). Its price table lags (DeepSeek on DeepInfra: 0.14 / 0.42), so
  registry prices are used and `price_drift()` logs differences above 20 %.
- LiteLLM calls OpenAI, NIM and DeepInfra through the OpenAI SDK, which retried 429s twice on its own even with
  `max_retries=0`; fixed with `allowed_openai_params=["max_retries"]` (probe: 3 requests before, 1 after).
  Anthropic, OpenRouter and Gemini use LiteLLM's own HTTP handler and send one request.
- Data policies: DeepInfra does not train on API data; OpenRouter endpoints send `provider.data_collection: deny`;
  Gemini trains on free-tier keys (left `unknown`); NIM trial terms unknown (blocked in confidential mode).

Acceptance (commands and results):
- `docker compose run --rm -v <backend>:/app worker sh -c "ruff check . && mypy && pytest -q"` -> All checks passed;
  mypy: no issues in 48 files; **155 passed, 12 deselected (live) in 64 s**.
- Recorded responses (respx): Anthropic SSE with cache read and write tokens, OpenAI-compatible (DeepInfra) SSE, NIM
  SSE with usage in the last chunk; 429 then 503 then success (3 attempts, backoff 1 s and 2 s); 401 falls back to
  OpenRouter and marks the endpoint unhealthy, OpenRouter body carries `data_collection: deny`; pinned model raises
  `model_unavailable`; no keys raises `no_model_available`.
- Pricing tests: formula, rounding, long-context price, trial list cost, reference cost.
- Registry tests: missing key falls back (planner -> GPT-5.5 without an Anthropic key), frontier role falls back to an
  open model with a warning, confidential mode blocks trial and unknown-training endpoints, trial switch, health and
  `missing` skip, profiles, fake mode, routing rules R1 to R9 with budgets.
- Integration tests (Postgres + Redis db 15): budgets for run, task, session and month (last month ignored), `llm_calls`
  records, health mark/expiry, discovery marks `minimax-m3.1-flash` missing when the list lacks it and survives a 503,
  token bucket (rpm 3: three tokens then a 20 s wait; per endpoint; timeout).
- One run of the public git import test failed on a GitHub network error and passed on rerun.
- Live smoke tests (`tests/live`, a tool-call round trip and a cache check per provider): **not run, no provider key
  is set**. A probe found that `NVIDIA_API_KEY` held the text of its `.env` comment, not a key (Compose behaviour,
  fixed, see ADR 0002), so the app had wrongly treated NIM as configured.

### 2026-12-08: M4 Agent loop and tools
Built:
- `app/events/writer.py`: event contract (plan 4.6 field lists, plus `todo.updated`), `EventWriter` (DB + Redis,
  serialised per session so seq order equals publish order), `Coalescer` (250 ms / 400 characters for text deltas,
  4 kB chunks for command output), `MemoryEventSink` for unit tests.
- `app/agent/prompts/*.md` (Appendix A) and `prompts.py`; `schemas.py` (Appendix B as Pydantic models).
- `app/agent/tools/specs.py` (tool schemas sorted by name, sets per role) and `runtime.py`: read_file, write_file,
  str_replace (read-before-edit with the sandbox's sha256 check), search (ripgrep, secret files excluded), list_dir,
  repo_map, bash (policy, approval hook, live output, process-group kill, file changes detected from git), run_tests
  (project test command or `test_narrow`, JUnit or text parsing for pytest/unittest/jest), git_diff (incl. untracked,
  secrets excluded), todo_write, ask_user (off unless a hook is given), finish. Read-only calls run 6 at a time; the
  rest run alone, in order.
- `app/agent/context.py`: message layout (system + project context as cache breakpoints, task + plan + handoff,
  conversation); project context from AGENTS.md/CLAUDE.md/README (max ~4k tokens), repo map (~2k tokens) and the
  verify commands, cached per worktree commit.
- `app/agent/loop.py` (executor loop: stop, run/task/session/month budgets, compaction at 70 % of the effective
  context once, then E6; nudge once when the model answers without tools; finish; loop detector; parse-error window),
  `loopdetect.py`, `compaction.py`, `store.py` (runs, llm_calls, tool_calls, messages, cost totals), `runner.py`.
- Fake models now have fake prices (plan 14); ADR 0003 records the other decisions.

Acceptance (commands and results):
- `docker compose run --rm -v <backend>:/app worker sh -c "ruff check . && mypy && pytest -q --cov=..."` -> All checks
  passed; mypy: no issues in 62 files; **185 passed, 12 deselected (live) in 81 s**; coverage of `app/agent`,
  `app/router`, `app/llm`, `app/registry`: **92 %** (gate 80 %).
- `tests/integration/test_agent_scenarios.py` (real sandbox + Postgres + Redis, FakeModel):
  - scenario 1 (quick edit, tests pass): search + read in parallel, todo list, `str_replace`, `run_tests`
    ("2 passed, 0 failed"), finish; `calc.py` fixed in the session worktree only (`git status`: `M calc.py`, main
    checkout unchanged); 4 `llm_calls`, 6 `tool_calls`, 2 assistant messages, session cost and estimated frontier
    cost updated; `file.changed` = calc.py +1 -1.
  - scenario 4 (loop): the third identical `read_file` ends the run with outcome `loop` (E4).
  - scenario 8 (cancel mid-command): stop during `sleep 100` -> outcome `cancelled` in under 5 s, `tool.completed`
    status `cancelled`, no `sleep` process left in the container.
  - every stored event: seq gap-free from 1, required payload fields present, each `tool.started` completes once,
    output and completion follow the start, first `run.started`, last `run.completed`.
  - cache prefix: for two different tasks the tools and the first two messages sent to Anthropic are byte-identical,
    with `cache_control` on both, and the task message differs.
  - tools tour: write without read refused (`not_read`), new file created, a file made by `bash` reported as added,
    `sudo` blocked, `.env` not readable or searchable, `../` path refused, `git_diff` shows new files, narrowed
    `run_tests` runs one test.
- Unit tests: loop paths (finish, blocked, nudge, parse errors -> endpoint unhealthy, step and cost budgets, session
  budget stop with `budget_reached`, stop before and during a call, no model, context -> compaction -> E6, loop),
  loop detector, test-output parsing, coalescing, contract checks, layout, compaction, schemas.
- No sandbox containers or `ca_ws_` volumes left after the run.

### 2026-12-08: M5 Session flow and streaming
Built:
- `app/api/sessions.py`: `GET/POST /projects/{id}/sessions` (create with the first message), `GET /sessions?query=`
  (title search, `ILIKE` with escaping, trigram index), `GET/PATCH/DELETE /sessions/{id}`, `POST /sessions/{id}/messages`
  (202, `Idempotency-Key`, `/plan /build /ask` and `@file` mentions parsed, 409 `session_busy`),
  `GET /sessions/{id}/messages` (paged), `/transcript?after_seq=` (events reduced to UI items, `app/events/transcript.py`),
  `/tasks`, `POST /sessions/{id}/stop`, `/resume`, `POST /approvals/{id}`, and `GET /sessions/{id}/events` (SSE:
  replay from the table, then the Redis channel, gap fill, `Last-Event-ID` or `?after=`, 15 s heartbeat).
- `app/agent/session_turn.py`: the `run_session_turn` job (see notes); `app/agent/control.py` (stop, approvals);
  `app/agent/slash.py`; job `cleanup_session` removes a deleted session's container, worktree and branch.
- Worker: running jobs are marked `interrupted` at shutdown and at start-up, with a `session.status` event (also after
  the janitor). `EventWriter.stage()` lets `message.created` commit with the message and its job.
- ADR 0004 records the decisions.

Acceptance (commands and results):
- `docker compose run --rm -v <backend>:/app worker sh -c "ruff check . && mypy && pytest -q --cov=app"` -> All checks
  passed; mypy: no issues in 67 files; **202 passed, 12 deselected (live) in 167 s**; total coverage **90 %**.
- `tests/integration/test_session_flow.py` (real uvicorn server for SSE, in-process worker loop with the real
  `run_job` and handlers, real sandbox, FakeModel):
  - post a message -> the stream delivers `message.created`, `session.status`, `routing.decision`, `task.status`,
    `run.started`, deltas, tool events, `file.changed`, `run.completed`, `session.summary`, `session.status idle`;
    disconnect after the first `tool.started`, reconnect with `Last-Event-ID` -> ids gap-free from 1 and identical to
    the stored events; a heartbeat arrives on an idle stream; follow-up message in ask mode answers from the same
    worktree; the transcript ends with the assistant answer.
  - stop during `sleep 100` -> `session.status stopped` **in under 2 s** (asserted), task `cancelled`, job
    `cancelled`, `tool.completed` status `cancelled`; the next message runs normally.
  - worker dies mid-run (job task killed) -> janitor marks the job and the session `interrupted` and emits the event;
    `POST /resume` -> the same task finishes (attempts 2), runs: `interrupted` then `finished`, `calc.py` fixed; a
    second resume is refused (409 `not_resumable`).
  - `git push` (policy "ask") -> `approval.requested`, session `waiting_approval`, `pending_approvals` in the
    session detail; allow for the session -> the command runs; statuses running -> waiting_approval -> running ->
    idle; the same command in the next turn runs without asking. Stop while waiting -> approval `expired`.
  - intake output that never matches the schema -> one repair call, then error `invalid_model_output`, session failed.
  - endpoints: project not ready 409, bad `@mention` 422, idempotent message (same key -> same message and job),
    paging, busy 409, stop of a queued turn, empty `/plan` 400, rename, policy change, search (and `100%_` matches
    nothing), delete -> 404 and the sandbox container removed by `cleanup_session`.
- Manual check on the running stack (fake mode, a temporary demo script): a turn running `sleep 15`;
  `docker compose restart worker` -> the session was `interrupted` 3 s later (worker log: `worker.interrupted_jobs`);
  `POST /resume` -> 202, the task passed on attempt 2, `finished-sleep` in the output. The stream through the Caddy
  proxy (`flush_interval -1`) delivered replayed events in 0.02 s with `X-Accel-Buffering: no`. Test data, the demo
  script and the session containers were removed afterwards.

### 2026-12-08: M6 Frontend core
Built:
- Shell (sidebar with session list grouped by project, user menu, theme toggle, skip link, Ctrl+K palette, Ctrl+B,
  `?` shortcuts), sign-in, Home (project picker, demo-mode banner, starters, recent sessions), Projects (table on
  desktop, cards on phones, delete by typing the name), New project dialog (Git / Zip / Empty with templates), project
  settings, Settings; Usage, Models and Evals are placeholders until M8/M9.
- Session workspace: transcript items (user, assistant markdown with Shiki, tool group, edit card with diff preview,
  command card, routing note, error, summary with Review / Merge / Undo, approval card, status line), Virtuoso above
  200 items, "Jump to latest"; composer (Build/Plan/Ask, policy, slash menu, @ file picker, Stop, queued message);
  header (rename, cost chip, export, delete); reconnect and interrupted banners.
- Right panel (resizable above 1280 px, full-width sheet below): Changes (Monaco diff inline / side by side / text,
  revert with stale-file confirm, undo last task, merge), Files (tree, filter, viewer, edit and save with 409
  handling), Terminal (xterm replay of agent commands and a command box), Tasks.
- Backend for the panel: worker RPC (ADR 0005), `/sessions/{id}/changes`, `changes/file`, `changes/revert`, `undo`,
  `merge`, `tree`, `files`, `file` (GET/PUT), `terminal` and `terminal/stop`; `file.changed` carries `call_id` and a diff preview; `/auth/me` reports `llm_mode` and
  whether a provider key is set (no key values).
- Demo script `app/llm/fake_scripts/quick_edit.yaml` for the FastAPI template.
- ADR 0005 (worker RPC and workspace panel), ADR 0006 (frontend data flow).

Acceptance (commands and results):
- Backend: `ruff format --check` (103 files formatted), `ruff check` all passed, `mypy` no issues in 70 files,
  `pytest -q` **208 passed, 12 deselected (live)** in 175 s (adds the workspace API tests and a concurrent
  `create_worktree` test, same process and other process).
- Frontend: `tsc --noEmit` OK, `eslint .` OK, `vitest run` **24 passed** (transcript reducer, SSE parser and backoff,
  formatting).
- Playwright on the **production** build (`docker compose build api web`, stack recreated), demo mode:
  **38 passed** (2.9 min):
  - `quick-edit.spec.ts`: create a project, send `[fake:quick_edit] add a hello endpoint`, streaming text, collapsed
    tool group, edit card, green command card, open Changes and see the diff, revert the file, undo.
  - `keyboard.spec.ts`: the same flow without the mouse (skip link, Tab, Enter, Space, arrow keys, Ctrl+J, Ctrl+1,
    confirm dialogs, Ctrl+K, `?`).
  - `a11y-screens.spec.ts`: home, projects, new project, session, session + Changes, session + Files,
    session + Terminal, settings, sign-in; axe (WCAG 2.2 AA tags) **zero serious or critical violations in light and
    dark** at 1440x900; screenshots at 1440x900 and 390x844 in both themes (36 files in `docs/screenshots/`).
- Fixed after reviewing the screenshots and axe output: tablist children, inactive tab and status text contrast
  (status text tokens mixed 25 % toward step 12), Monaco aria labels and dark diff backgrounds, hydration mismatch on
  Home, command palette crash, Monaco model dispose error, phone panel sheet only 3/4 wide (Tasks tab cut off), composer
  placeholder clipped on phones, skip link target not focusable.

### 2026-12-08: M7 Planner, tasks, verifier, router, escalation, review
- Backend: verifier ladder (`app/agent/verifier.py`: setup once per sandbox start, build, lint, typecheck, test,
  acceptance; `Verification` rows, `verification.*` events), error signatures (`signature.py`), escalation triggers
  E1-E7 and bounds (`escalation.py`), review gate with seeded sampling (`review.py`), handoffs (`handoff.py`), plans
  (`plans.py`: clean, topological order, store, approve with edits), the per-task loop (`orchestrator.py::TaskRunner`),
  plan dispatch, retry and the `task_failed` approval in `session_turn.py`; API `GET /sessions/{id}/plan`,
  `POST /plans/{id}/approve|reject`, `GET /sessions/{id}/tasks/{task_id}`; tasks list adds key, plan, routing rule
  and reason, model display name and tier.
- Frontend: plan card (Spec / Plan / Decisions, tasks, edit titles, order and acceptance, Approve and build, Reject with
  feedback), verification card per round of checks, routing and escalation notes with model names, task-failed card
  (retry with the rescue model / skip / stop), progress strip ("Task N of M"), Tasks tab rewrite (plan title, model
  chip with tier, attempts, cost; expand for routing reason, acceptance checks, checks run, escalations, model runs);
  the summary card says "N of M tasks passed" for an unfinished plan and shows model display names.
- Demo script `app/llm/fake_scripts/plan_demo.yaml` (Blank project). ADR 0007.

Acceptance (commands and results):
- Backend: `ruff check` and `ruff format` clean, `mypy` no issues in 78 files, `pytest -q` **252 passed, 12 deselected
  (live)** in 303 s. Includes FakeModel scenarios 2 (reflect), 3 (escalate), 5 (plan of 3 tasks), 6 (replan) and 7
  (budget stop), plan reject, stop then retry with the rescue model, with DB rows for routing decisions and
  escalations; 37 unit tests cover every routing rule and every escalation trigger.
- Frontend: `tsc --noEmit`, `eslint .` clean; `vitest run` **28 passed** (adds plan, task, verification-round and
  model-name reducer tests).
- Playwright on the production build: **47 passed** (7.7 min), including `plan-build.spec.ts` (plan card, edit,
  approve, three verified tasks, Tasks tab with models and costs, task detail) and axe with zero serious or critical
  violations on the new `session-plan` and `session-tasks` screens in light and dark; screenshots at 1440x900 and
  390x844 in both themes in `docs/screenshots/`.
- Found and fixed while testing: the first demo run showed the full E2 path (reflect, escalate to frontier, stop,
  task-failed card) because the script overwrote README.md without reading it; the e2e waits were too short for the
  FastAPI template's `pip install` setup (about 45 s); the summary card said "Done" for a plan with a stopped task;
  routing notes read "Routed to the small" and summary listed raw model ids.

### 2026-12-09: M8 Cost, usage, models and routing UI (and General chat)
- Backend:
  - New endpoints:
    - `GET /usage`: KPIs and spend per day by tier, by model, by role and by session, from SQL aggregates, with
      project, session and date filters.
    - `GET /models`: status per model and endpoint (available, no key, unhealthy, missing, trial only, disabled),
      p50 latency and 5-minute error rate from `llm_calls`, and the cost of a connection test.
    - `POST /models/{id}/test`, `POST /models/refresh` and `POST /models/{id}/enabled`.
    - `GET|PUT|DELETE /routing`: overrides kept in the `settings` table, validated against the registry.
    - `POST /projects/chat`.
  - Budget errors carry `limit_usd` and `spent_usd`.
  - "Out of credits" errors from a provider park the endpoint for 60 minutes instead of being retried.
  - The final text of a streamed reply is built from the streamed pieces, because NIM duplicated it.
  - Summary events carry model display names and a readable test line ("1 passed").
- Frontend:
  - Usage page: period and project filters, five KPI tiles, a stacked bar chart by tier (legend totals, tooltip,
    table view), sortable model and session tables.
  - Models page: status with icon and text, endpoints, a connection test that names its cost first, enable or
    disable, and Check model lists.
  - Routing card: profile, model order per role (drag or arrows), thresholds, run budgets, confidential and trial
    toggles, Save, Discard and Reset.
  - Cost popover: spend by model and by role, and cache hits.
  - Budget dialog.
  - General chat: "General chat (no project)" in the Home picker. Chat hides the mode picker and always asks.
- Chart colours are violet-9 for frontier, grass-9 for open and cyan-9 for small. They pass the dataviz palette
  validator in light and dark. See ADR 0008.

VERIFY (2026-12-09, live, owner's NVIDIA key; also recorded in `backend/config/models.yaml`):
- NIM discovery lists five usable endpoints: nim-minimax-m3.1-flash, nim-glm-5.3-flash, nim-kimi-k3.1-pro,
  nim-nemotron-3-ultra and nim-nemotron-3.5-lightning. The NIM smoke tests passed (2). A General chat question was
  answered by MiniMax M3.1 Flash.
- OpenAI: the key is valid, but the account has no credits (429 `insufficient_quota`).
- Anthropic: no key.

Acceptance (commands and results):
- Backend:
  - `ruff` and `mypy` are clean (81 files).
  - `pytest -q`: **262 passed, 12 deselected (live)**.
  - New `test_m8_api.py` checks:
    - usage figures against direct SQL sums
    - model statuses in live and demo mode
    - the connection test
    - the routing round trip: only the differences are stored, and they reach the registry and the router
    - the General chat project
  - New unit tests cover quota classification, streamed text and the summary test line.
- Frontend:
  - `tsc` and `eslint` are clean.
  - `vitest run`: **31 passed**. The new budget dialog tests check that:
    - it does not open for a replayed error
    - it opens for a new error, naming the budget, the spend and where to raise it
    - a run budget links to Models
- Playwright (`scripts/dev.sh e2e`): **68 passed** (7.5 min).
  - New `cost-models.spec.ts` covers:
    - the cost popover
    - Usage KPIs, the chart's table view and the tables
    - a Models connection test with its cost
    - routing save, reload and reset
    - a General chat question
  - axe finds zero serious or critical violations on the new screens (`usage`, `models`, `session-cost`,
    `home-chat`) in light and dark.
  - Screenshots at 1440x900 and 390x844 in both themes are in `docs/screenshots/`.
- Reviewing the screenshots found and fixed:
  - repeated y-axis ticks ("$0.02" twice), and a clipped "$"
  - the model and session tables clipped side by side at 1440 px (they now stack below 1600 px)
  - the summary card showing a raw model id and the test result as JSON
  - two icons in the General chat picker, and a Build mode shown for chat
  - `/clear` in a chat session selecting the hidden chat project on Home
- Some screenshots show sessions as "8 hr. ago" because the laptop slept during one background run. The host and
  container clocks agree.

### 2026-12-09: Token optimisation (owner request, ADR 0010; outside the milestone list)
Built (details and reasons in `docs/adr/0010-token-optimisation.md` and plan section 5.12):
- Command output is filtered before truncation (`app/sandbox/output.py::clean_command_output`): escape codes,
  progress redraws, repeated and number-only-different lines, blank runs. `bash` results are cut to 1,500 + 4,500
  characters; `run_tests` and verifier excerpts are filtered too. Error signatures still use the raw output.
- Token estimates (`app/llm/tokens.py`): LiteLLM's bundled tokenizer (offline) with a per-run correction factor
  learnt from the provider's prompt tokens; used for compaction and E6 in `loop.py`.
- `role_limits` in `models.yaml`: output limit per role and `reasoning_effort` (only for `supports.reasoning_effort`
  models: GPT-5.5, Gemini 3.5 Flash; never Claude, where it would switch thinking on).
- Response cache (`app/llm/response_cache.py`, Redis, `RESPONSE_CACHE_TTL_S`): intake, titles, approaches-tried and
  history summaries only; hits are `llm_calls.status = 'cached'` with zero tokens. Not for agent steps, tools, cut-off
  answers, fake endpoints or eval runs.
- Running session summary: migration **0002** (`sessions.history_summary`, `history_summary_until`);
  `SessionTurn._fold_history` folds older messages once 6 are waiting; 6 recent messages stay verbatim.
- Optional local model: `ollama-local` (Ollama, `OLLAMA_API_BASE`, `api_base_env` in the endpoint schema),
  bound last for intake and small. Compose maps `host.docker.internal` to the host gateway.
- `GET /usage` KPIs: `tokens`, `tokens_per_resolved_task`, `wasted_tokens`, `wasted_cost_usd`, `wasted_share`,
  `cached_responses`. Wasted = runs named in `escalations.from_run_id`, plus runs of failed tasks.

Acceptance (commands and results):
- `docker compose run --rm -v <backend>:/app worker sh -c "pytest -q --cov=app"` -> **289 passed, 12 deselected
  (live) in 357 s**, coverage **89 %**. `ruff format --check`, `ruff check`, `mypy` (91 files) clean.
- New tests: `tests/unit/test_token_optimisation.py` (filtering, estimator, role limits, cache hits and exclusions,
  Ollama endpoint, history split and render) and `tests/integration/test_token_efficiency_api.py` (wasted tokens and
  cached responses against seeded runs and escalations).

Open:
- VERIFY with live calls: `reasoning_effort` on GPT-5.5 and Gemini (OpenAI key has no credits) and Ollama's
  `num_ctx` (no Ollama server here).
- M9's report should add tokens per resolved task per profile, waste included.
- Not committed: the working tree also holds M9 work in progress by another session in the same files
  (`session_turn.py`, `client.py`, `models.yaml`), so the owner decides how to split commits.

### 2026-12-09: Whole-app check with a live session (owner request, ADR 0011)
Changed:
- Usage page: a "Tokens" section with three tiles (tokens per resolved task, wasted on replaced attempts, answers
  from cache); `schema.d.ts` regenerated; `cost-models.spec.ts` checks 8 KPI tiles and the new section. Screenshots
  `docs/screenshots/usage-*` retaken at both sizes and themes.
- Zip upload returned 500: `/data/uploads` on the named volume was owned by root and the api runs as uid 1000. The
  image now creates it owned by `app`, and the worker (root at start) fixes an existing volume
  (`app/workers/startup.py::ensure_upload_dir`, `tests/unit/test_worker_startup.py`).
- Model outages (ADR 0011): LiteLLM wraps a provider error raised while streaming in `MidStreamFallbackError`, so an
  OpenAI `insufficient_quota` looked like an unknown error and was retried. `client.root_error` follows
  `original_exception`; `model_unavailable` now maps to E7 (switch to the next model in the tier, then escalate when the
  tier has no other model); the planner tries up to 3 models. Test: `test_model_down_switches_then_escalates`
  (`m7_model_down.yaml`) and a classify-error unit test.
- Acceptance checks: the live planner wrote a `test` acceptance item as a whole command, which the verifier wrapped in
  `test_narrow` again (`python -m unittest -q 'python -m unittest -q tests...'`), so a correct task was blocked.
  `verifier.narrow_test_command` strips the template's own prefix and runs other whole commands as they are; the
  planner prompt says a `test` item is a test id only. E7's text now covers an unreachable model too.
- Fallback memory (ADR 0011 point 4): a second live run failed because the planner's MiniMax stream stalled for 6 min
  and the next try went back to GPT-5.5 (its 5-minute unhealthy mark had expired). Runs now carry `avoid_models`
  (planner retries, and the model an E7 switch leaves), and a stream that sends nothing for 120 s after its first
  chunk is cut (`client.iter_with_idle_limit`). Tests: `tests/unit/test_model_fallback.py`.

Acceptance (commands and results):
- `docker compose run --rm --no-deps worker sh -c 'ruff check . && ruff format --check . && mypy && pytest -q -m "not
  live"'` -> **297 passed, 1 skipped, 12 deselected in 349 s**; ruff, format and mypy (91 files) clean.
- Frontend: eslint, tsc, vitest (31) pass.
- e2e (81 specs): could not finish today. The fastapi template's `pip install -e ".[dev]"` stalls on this network
  (PyPI index at about 2 KB/s, read timeouts on files.pythonhosted.org), so both worker slots block; seen by watching
  the sandbox processes during a single-spec run. The same suite passed 68/68 earlier today. Rerun when the network is
  normal.
- Live session 01M9CQF8WSE7GF812KXB64S1QE (NIM free trial, `textkit` zip: fix `word_count`, add `slugify`): the planner
  fell back from GPT-5.5 (no credits) to MiniMax M3.1 Flash. The first executor run wrote both functions; the code passes
  the project's tests and 3 hidden tests. T1 was nevertheless blocked by the doubled acceptance command (fixed above).
- Live session 01M9CSN8QK4K96PW29RXP9HKFJ (after the acceptance fix): failed in planning. GPT-5.5 failed, MiniMax's
  stream stalled 6 min then returned 500s, and the third try went back to GPT-5.5. This led to the fallback-memory fix.
- Live session 01M9CXFPYQN23JBP4R2KM13MQ0 (all fixes deployed): **both tasks passed, 1,098 s, USD 0**.
  - Planner: GPT-5.5 unreachable (DNS failure for api.openai.com from the containers that hour), then MiniMax planned
    in 462 s.
  - T1 was routed to the frontier executor. GPT-5.5 was unreachable, so E7 switched to MiniMax (plan 5.2 fallback).
  - The test, acceptance and required review stages passed for T1 and T2.
  - The agent's code passes its own tests and 3 hidden tests (word_count, slugify basics, max_length).
  - Usage: 29 calls, 120,745 tokens, 60,372 tokens per resolved task, 2 cached responses.
  - Most of the time is NIM latency (the free trial answers slowly).

### 2026-12-09: M9 Evaluation harness v1 (ADR 0009)
Built:
- Dataset `evals/` (built by a subagent): tasks T01-T10 over three small repos (`py-todo-api`, `ts-utils`,
  `py-cli`) with hidden tests and reference solutions. `evals/verify_tasks.sh` checks each task three ways: the repo's
  own tests pass, the hidden tests fail before the solution and pass after it. Its final run: 10/10 as expected.
- Backend `app/evals/`: `tasks.py` (format, loader), `estimate.py`, `runner.py` (in-process, one eval project per task
  and profile, hidden tests in the session's sandbox), `stats.py` (McNemar exact, paired bootstrap, non-inferiority
  margin 5 points), `report.py` (Markdown), `run.py` (CLI). API `app/api/evals.py`. UI `/evals`: list, New run dialog
  with estimate and required cap, run detail with metrics, paired comparison and per-task matrix.
- Shared eval package cache (`EVAL_CACHE_VOLUME`, default `coding-agent-evals-cache`), mounted over each eval
  sandbox's `/workspace/.cache`. User projects keep their own cache on the project volume (`CACHE_ENV` in
  `sandbox/manager.py`, which also re-enables pip's cache and raises download timeouts).
- Fixes found on the way: an eval run whose job died in a worker restart blocked new runs (`jobs/queue.py` now marks
  it failed, and starting a run closes leftovers); a finished run lost `llm_mode` because the runner replaced the
  summary (now merged); the screenshot spec creates only the data the selected screens need and waits for
  animations; the metrics table fits a phone for two profiles.

Acceptance (commands and results):
- `docker compose run --rm --no-deps -e LLM_MODE=fake worker python -m app.evals.run --name "M9 fake acceptance"
  --max-usd 100 --report /eval_reports` -> 20/20 items done: hybrid 10/10 and frontier_only 10/10 resolved, false
  passes 0 %, McNemar p = 1.000, cost ratio 0.205 (95 % CI 0.037 to 0.492). Report:
  `docs/eval_reports/2026-12-09-fake-7hy711.md` (marked as a demo-mode pipeline test).
- Unit tests `tests/unit/test_eval_stats.py` check McNemar and the bootstrap against known values;
  `tests/integration/test_eval_runner.py` and `test_evals_api.py` pass, including the restart case;
  `test_sandbox.py -m docker` covers both caches.
- e2e `tests/e2e/evals.spec.ts` passed (1.2 min, demo mode). Screenshots `docs/screenshots/evals-*`, `eval-new-*` and
  `eval-run-*` at 1440x900 and 390x844 in light and dark (12 passed with axe), reviewed.

Open:
- The real run (plan M9 acceptance 2): there is no working frontier key (no Anthropic key, OpenAI without credits), so
  hybrid vs frontier_only cannot be measured yet. Ask the owner before any real run (estimate about USD 15).
- Tokens per resolved task per profile in the eval report (suggested by the token-optimisation session).
- `coding-agent-evals-cache` is a Docker volume created for this; `docker volume rm` it to reclaim space.

### 2026-12-11: Token and frontier cost reductions (owner request, ADR 0013; outside the milestone list)
The proposal is `docs/lean-token-design.md`, built from the live usage of 2026-12-09. What changed:

Context:
- **C1 task pack.** `agent/taskpack.py` loads up to 4 files by code: the planner's `files_hint`, else ripgrep on the
  task's code terms. They become a separate user message after the task and are counted as read
  (`ToolRuntime.preload`).
- **C4 masking.** `compaction.mask_old_results` turns tool results older than the newest 3 into one line. It works in
  batches of 10 on caching endpoints and at once elsewhere.
- **F1 rolling cache.** `context.with_rolling_cache` adds a third Claude cache breakpoint on the newest message.
- **C2 and C3 smaller defaults.** README cut at 6k characters; `read_file` 400 lines and `search` 50 results by
  default.

Loop:
- **L1** rewritten executor prompt, plus **F7** `executor_frontier.md` for the frontier executors.
- **L2** `todo_write` only when `est_files` is 3 or more.
- **L3 fresh retry** (`ActiveRun.restart`, `TaskRunner.repair_note`) when a retry would continue over 12k tokens.
- **L4 token budgets per run** (`Budget.max_input_tokens`).

Models:
- **M1** the title comes from intake.
- **M2** `role_limits.thinking: false` sends an endpoint's `no_thinking_params`; the reviewer gets 2k tokens and low
  reasoning.
- **M3** `planner_budget`: 15 steps and 120k tokens.
- **M4 advisor role.** One tool-free frontier call writes `AdvisorAdvice` and a fresh open run follows it.
- **M5** per-endpoint `prompt_cache` (NIM MiniMax: none).

Frontier levers:
- **F2** R5-hard is `advise_then_open`, with a required frontier review.
- **F3** Sonnet first for planner and reviewer; `planner_deep` (Opus) for new projects and hard work.
- **F5** one fresh restart on E4, E5 and E6.
- **F6** the advised retry avoids the failed model's family.
- **F8** sampled reviews go to `reviewer_lite`.

The escalation ladder from the open executor is now:
1. Reflect.
2. Restart (E4, E5, E6 only).
3. Advisor plus an open retry.
4. Frontier executor.
5. Stop or rescue.

`advisor: false` or `lateral_before_frontier: false` in `routing.yaml` switches the extra steps off.

Fixes found on the way:
- YAML reads `off` as `false`, so `thinking` is a boolean.
- `no_thinking_params` merges into an endpoint's own `extra_body`.
- The rolling breakpoint can sit on the task message.
- After a replan into R5, the advisor step runs too: it used to start the open executor without advice, which looped
  into a second plan conflict and a stop.
- When the advisor gives no answer, the frontier executor works with the rule's normal review.

Line endings:
- Files edited from the host with Python had become CRLF. They were converted back to LF.
- Ten other files in `backend/` (not touched here) are CRLF in the working copy. Git normalises them on commit
  (`.gitattributes`).

FakeModel:
- `first_request` skips the task pack and the fresh-retry note.
- New script keys `<role>@fresh`, `<role>@advised` and `<role>@handoff` give a new run its own steps.
- `planner_deep` and `reviewer_lite` use the `planner` and `reviewer` scripts unless named.

Tests:
- Unit: new `tests/unit/test_lean_tokens.py`, 20 tests:
  - masking and its batches; the pack being hidden;
  - the rolling cache and `cache_control`; `cache_mode`;
  - `code_terms` and `rank_matches`; building the pack;
  - todo and read defaults; the README cap;
  - planner and token budgets; R2 staying on the frontier;
  - the `cheaper_first` ladder; `family`; `AdvisorAdvice` in the task message;
  - the run token budget; masking during a run; `thinking: false` params.
- Integration, in `test_m7_scenarios.py`:
  - `test_escalation_asks_the_advisor_before_a_frontier_run` (`m7_advise`);
  - `test_a_loop_gets_one_fresh_restart` (`m7_restart`);
  - `test_a_long_retry_starts_a_fresh_conversation` (`m7_fresh`, through a routing override);
  - scenario 6 now covers replan → R5 → advisor → open executor → required review.
- Tests updated for the new defaults: `test_registry`, `test_agent_parts`, `test_m7_parts`,
  `test_token_optimisation`, `test_m8_api` (the planner is Sonnet first), and `test_session_flow` (the title comes from
  intake; no title run).
- ruff, format and mypy (95 files) clean. Frontend: eslint and `tsc --noEmit` clean (after `next typegen`).
- Full suite (`-m "not live"`): **361 passed, 2 failed, 1 skipped, 12 deselected (846 s)**. Both failures pass when run
  alone on a quiet stack:
  - `test_approval_for_ask_command` is a race in the test: `set_session_status` commits before it emits the
    `session.status` event.
  - `test_workspace_api::test_changes_files_revert_undo` is sandbox flakiness.
- Across three runs, `test_sandbox.py` and `test_workspace_api.py` failed in a different combination each time (empty
  `docker exec` output). The sandbox code has not changed since 12-09, and they pass alone. Load on Docker Desktop is
  the likely cause (other projects' containers were running too).

Open:
- VERIFY live:
  - Anthropic reads a cache breakpoint on a `tool_result` (`cache_read_input_tokens` on step 2 of a Claude run);
  - `no_thinking_params` per provider (none set yet; `thinking: false` does nothing until then).
- The M9 evaluation against real models decides which defaults stay: tokens per resolved task and the pass rate per
  change. Ask the owner first; it costs money.
- Not built: F9 (routing tuned from results), F10 (a frontier spending guard per session; new approval kind and UI),
  M5's automatic cache measurement, and editing `max_input_tokens` and `planner_budget` in the routing card.
- `frontend/src/lib/api/schema.d.ts` was not regenerated (the api container runs the old code). The routing card
  keeps the new defaults fields through the draft spread.

### 2026-12-11: Planner context and budget (owner request, ADR 0014; outside the milestone list)
The owner found that the frontier planner spends many tokens learning the codebase. Before this change the planner
started with about 15k tokens and then read in a loop: old reads were never hidden, so each file was sent again on
every step. The 120k-token budget counted cache reads in full, and at that limit the run ended with no plan. Only 3
live planner runs are recorded (MiniMax on small repos); no frontier planner run has been measured yet.

Built (details in `docs/adr/0014-planner-context-and-budget.md`):
- **P1 focused repo map.** `taskpack.focus_files` picks up to 20 files: @mentions and named paths, then the best
  ripgrep matches for the request's code terms. The planner's repo map (`ProjectContextCache.get(priority=...)`) and
  its `repo_map` tool list them first. The task pack reuses this search (`build_task_pack(located=...)`). Executors
  keep the plain, byte-stable map.
- **P2 masking for the planner.** It keeps its newest 5 tool results (`PLANNER_KEEP_RESULTS`, `RunState.mask_keep`),
  and its prompt asks for short notes after each round of reading.
- **P3 batched reads.** The planner prompt asks for every read and search it needs in one turn.
- **P4 wrap-up.** At 70 % of the run's token or cost budget, or on its last step, a planner run gets a note to stop
  reading and answer. Tool calls after the note are not run. It has 3 more calls (`WRAP_UP_CALLS`), then BUDGET as
  before. Executors still stop at their budget, because E5 depends on it.
- **P5 token budget weight.** `loop.budget_tokens` counts cache reads at 0.1 in `max_input_tokens` for every run.
- `loop.executor_loop` checks the step budget at the top of each step (`_budget_spent`), not in the `while` condition.
- Docs: ADR 0014, `docs/workflow-overview.md` step 2.

Tests:
- New `tests/unit/test_planner_budget.py`, 12 tests:
  - the cache-read weight;
  - wrap-up then an answer; wrap-up giving up after 3 calls; the last step kept for the answer;
  - executors still stopping at their budget;
  - `_near_budget` on cost, tokens and steps;
  - the planner keeping 5 results;
  - `focus_files` (order, cap, never raises); the task pack reusing the search;
  - the context cache keyed by focus, with executors' plain map unchanged.
- ruff, format and mypy (95 files) clean.
- Full suite (`-m "not live"`) on a quiet stack: **374 passed, 1 skipped, 12 deselected (399 s)**.
- An earlier run at the same time as a peer's full suite failed `test_eval_runner::test_eval_run_demo_mode` with a
  SQLAlchemy error. That test passed alone and in the quiet run: two suites on the shared test db conflict (see above).

Open:
- The thresholds (70 %, 3 calls, keep 5, 20 files, weight 0.1) are starting values for the M9 evaluation to tune
  (real models cost money: ask the owner first).
- Not built (ADR 0014 alternatives): an open-model scout brief for the planner, outline-only reads, and an open
  planner for small plans.

### 2026-12-11: Live check on a real repository (owner request, ADR 0015; outside the milestone list)
The owner asked for a full check of whether the agent makes correct changes on a hard repo, with live models.
- **Anthropic key.** The key given in chat was rejected by the Models API: HTTP 401 "invalid x-api-key", with both
  `x-api-key` and `Bearer`. Nothing was stored. The owner needs to put a valid key in `.env` before any Claude run.
- **Task H01.**
  - Repo: pallets/click at `6ca1f70` (12.5k lines of source, 2,651 tests, no `.agent/agent.yaml`).
  - Prompt: the issue behind upstream commit `7e2545f` (option names that collide after `token_normalize_func`).
  - Hidden tests: that commit's 9 tests. Reference solution: its `core.py`.
  - Checked in the sandbox: base tests pass, the hidden tests fail before the fix (3 of 9) and pass after it, and the
    full suite passes with the reference solution.
  - The task files stay outside the project: a dataset folder mounted at `/live` (task paths can be absolute).
- **How it was run.** `docker compose run --rm --no-deps -v <backend>:/app -v <dataset>:/live:ro -e LLM_MODE=live
  worker python -m app.evals.run --dataset /live/tasks --profiles open_only --limit 1 --max-usd 1 --report
  /eval_reports --yes`. This runs in a one-off container, so the shared api and worker are not touched. The NVIDIA
  trial is free.
- **Run 1** (report `docs/eval_reports/2026-12-11-live-z2hej6.md`, 953 s):
  - Intake failed twice (invalid JSON), so the task took the default route R9 to the open executor.
  - MiniMax M3.1 Flash: 25 reads and searches, then E5 at step 13 (80k tokens).
  - Fresh restart, then Kimi K3.1 Pro made the fix and stopped at step 14 (E5).
  - The advisor (Kimi) gave invalid output, so the task escalated to Nemotron 3 Ultra. It checked the fix by hand and
    stopped at step 12 (E5).
  - Result: the code is right (hidden 9/9, click's suite passes), but the task failed: no verification, no regression
    tests, and an unused `import pytest`.
- **Found and fixed (ADR 0015):**
  - D1: detected checks use only tools that setup installs (click keeps pytest in a `tests` group and mypy unused),
    and lint is `ruff check --no-fix .`.
  - D2: `FIRST_CHUNK_TIMEOUT_S = 180`. NIM's GLM-5.3-flash accepted calls and never answered; agent steps waited
    600 s on each of 6 tries. GPT-5.5, Gemini and Claude are exempt because they may think silently for minutes
    (ADR 0011 point 5; raised by the ADR 0011 session).
  - D3: Claude 5.5's thinking-block 400 after history edits gets one retry without the blocks (VERIFY live).
  - D4: the open executor's `max_input_tokens` goes from 80k to 240k (40 steps at about 6k tokens each).
  - D5: the response cache keeps only answers that pass the caller's schema check. Run 2's intake replayed run 1's
    broken replies from the cache, in 0 ms.
- **Run 2** (report `docs/eval_reports/2026-12-11-live-gtkmp4.md`, about 16 min, 37 calls, about 498k input
  tokens, USD 0):
  - MiniMax was rate-limited (six 429s), and the run moved to Kimi.
  - Kimi made the fix in 25 steps and added 7 regression tests.
  - Verifier: setup (`pip install --group tests`), lint and tests passed. Task passed.
  - Hidden tests 9/9. Click's suite on the agent's tree: 2,667 passed.
  - The fix has the same rule as upstream (same option and same on/off side).
- **Also seen, not changed:**
  - Intake on Nemotron 3.5 Lightning is unstable. In 10 replays of the same request it said "hard, needs a plan"
    6 times, "easy" 3 times and "question" once. A "question" turns a Build request into an ask run.
  - The advisor on Kimi gave invalid output twice.
- Tests:
  - New or changed: `test_detect.py` (4 new, 1 changed), `test_llm_client.py` (2 new, plus 6 for the D2 exemption),
    `test_token_optimisation.py` (1 new), `test_lean_tokens.py` (budget value), `test_sandbox.py` (lint command).
  - Unit suite: 296 passed after D1 to D4.
  - Full suite after D5, including the ADR 0014 session's uncommitted work: ruff, format and mypy clean; 381 passed,
    1 skipped.
  - After the D2 exemption: ruff, format and mypy clean; `test_llm_client.py` and `test_token_optimisation.py`
    32 passed.
- Next:
  - With a valid Anthropic key and the owner's OK, run H01 in `hybrid` (estimate USD 0.61) and `frontier_only`
    (USD 4.07).
  - Check D3 from the log (`llm.thinking_binding_mismatch`).
  - Check whether `output_config.effort` should be sent to Claude: it is not sent today, so Sonnet 5.5 runs at its
    default `high` effort.

### 2026-12-11: Logic check after the verifier (owner request, ADR 0016; outside the milestone list)
The owner asked for a stronger check that generated code does what the request says, not only that the tests pass.
- **Built (ADR 0016).**
  - The new step runs after the verifier passes: contract, hunt, run, second look. The checker roles are `checker`
    and `checker_deep`.
  - Settings: `routing.yaml defaults.logic_check`.
  - Code: `app/agent/logic_check.py`. Prompts: `checker*.md`. The UI shows a "Logic check" chip.
- **Time limits.** One checker call on NIM streamed for 23 minutes without breaking the 120 s idle limit. Each checker
  call now has a whole-call limit in `UTILITY_TIMEOUT_S`: contract 240 s, hunt 480 s, second look 180 s. On a timeout,
  the next checker model takes the call.
- **Live check.**
  - Setup: a scripted executor writes `Bank.transfer`, and a real checker (Kimi K3.1 Pro on NIM, USD 0) runs the
    real API, worker and sandbox.
  - Scratch harness, not in the repo: `test_zz_live_logic.py` with two executor scripts.
  - Planted bug (passes its own happy-path test):
    - The checker caught both bugs with independent tests: amount 0 or negative was accepted, and an unknown receiver
      left the sender already debited. Hypothesis was used.
    - Each time, the executor got the failing cases, fixed the code, the re-run passed with no model call, and the
      task passed with 2 attempts.
    - This happened in all 3 runs. No check files were left in the project.
  - "Correct" code, run 2:
    - The checker found a real bug in the reference code: `if amount <= 0` lets NaN through and corrupts both
      balances.
    - The scripted executor cannot fix code, so the task stopped after 3 attempts and asked for approval, as designed.
  - Corrected code (`if not amount > 0`, non-numbers raise ValueError), run 3: task passed on attempt 1. Three
    independent tests passed (one property-based); no false alarm. The assumptions are listed in the summary.
  - Run 1 of the correct-code scenario hung on the 23-minute call above, before the time limits existed.
- Tests:
  - New: `tests/unit/test_logic_check.py` (25) and `tests/integration/test_logic_check_scenarios.py` (3).
  - Changed expectations: `test_session_flow.py` and M7 scenario 6, which now include the extra contract call.

### 2026-12-11: Spare NVIDIA keys and a live Claude check (owner request, ADR 0017)
- **Claude.**
  - The `.env` key is valid now: the Models API returns 13 models, including the four in `models.yaml`.
  - The running app was created after the key was set.
  - Live through `ModelClient` (scratch test, USD 0.025 at list price):
    - Haiku 5.5, Sonnet 5.5 and Opus 5.5 each did a tool-call round trip.
    - Sonnet's prompt cache wrote 5,651 tokens and then read them back.
    - An edited history with replayed messages worked.
  - D3 is still VERIFY: on these short prompts Claude returned no thinking blocks.
- **NVIDIA keys.**
  - The owner gave two more build.nvidia.com keys: `NVIDIA_API_KEY_2` and `_3` in `.env`, never printed.
  - Each of the three keys answered MiniMax M3.1 Flash and Nemotron 3 Ultra (HTTP 200).
- **Spare keys (ADR 0017).**
  - `spare_key_envs` on an endpoint. The client uses the main key while it has rpm room, then a spare.
  - A 429 rests a key for 60 s; a 401/403 or no credits rests it for an hour. The move to another key is immediate
    and does not count as a retry.
  - 5xx errors and timeouts keep the old rules.
  - Health, usage and the Models page stay per endpoint.
- Tests: 8 new in `test_llm_client.py`. Spare-key behaviour is covered only by these unit tests: live run 3 hit no
  429, so it never switched keys.

### 2026-12-11: Deploy setup for Vercel and a backend server (owner request, ADR 0018)
- The owner chose a split: the frontend on Vercel, and the backend on their own Linux server with Docker.
- Frontend:
  - On Vercel, `/api/*` is forwarded to `BACKEND_ORIGIN`, and a missing or `http://` value fails the build.
  - The security headers move from Caddy into Next.js, and there is no standalone output.
- Server:
  - `deploy/docker-compose.server.yml` publishes 80/443, serves only `/api/*` through `deploy/Caddyfile.server`
    (automatic HTTPS, HSTS) and drops the web service.
  - It forces `AUTH_MODE=password`, `COOKIE_SECURE=true` and `APP_ORIGIN`.
  - `.env.example` gains `API_DOMAIN` and `ACME_EMAIL`.
- Checked locally, in throwaway containers built from the frontend's `deps` stage (no `.next` in the project folder):
  - the Vercel build guard fails on an `http://` backend;
  - the Vercel-mode build works with the rewrite and without standalone output;
  - a local build forwarding to the running API: `/api/v1/healthz` 200, `/api/v1/auth/me` 401 from the API, and
    pages 200;
  - frontend typecheck, lint and 31 unit tests pass;
  - the merged server compose config is right (proxy waits for the API only, no web), and `caddy validate` passes.
- Open (VERIFY on the first deploy): whether Vercel's proxy keeps the `Origin` header and `Set-Cookie`, whether it
  keeps SSE open, and its upload size limit.
- The Vercel CLI (56.5.0) is installed, but its saved token is invalid: the owner must run `vercel login`. (Done later
  that day.)

### 2026-12-11: First Vercel deploy, through a tunnel from this PC (owner request, ADR 0019)
- **The failure.** The first production build failed on the ADR 0018 guard: `BACKEND_ORIGIN` was unset. The owner
  chose to run the backend on this PC behind a Cloudflare quick tunnel.
- **SSE through the tunnel.**
  - Problem: sign-in worked, but the events stream delivered nothing through the tunnel (no bytes in 40 s). It
    delivered at once inside Docker. Quick tunnels hold a response until it ends.
  - Fix: long-poll mode, `SSE_LONG_POLL_S`. A response ends 0.3 s after it has sent events, or after N idle seconds.
    The client asks again after 250 ms from its last seq, and a clean end is no longer counted as a failure.
- **Other changes:**
  - `APP_ORIGIN` is a comma list;
  - the cookie gets `Secure` on HTTPS requests (`X-Forwarded-Proto`).
- **Peer review.** Peer session coding-agent-76 pointed out the risk of a public sign-in on a PC whose Docker also
  runs other projects. It is recorded in ADR 0019, together with an instruction to stop the tunnel after use.
- **Checked on production through Vercel and the tunnel:**
  - healthz 200; `/me` 401;
  - sign-in 200 with the Vercel `Origin`, 403 with a foreign one;
  - the cookie is `HttpOnly; SameSite=Lax; Secure`;
  - the session list is 200;
  - the replay arrives (172 lines, as on localhost);
  - a live event published 3 s into an idle response arrived 0.9 s later.
- **Tests:**
  - new `tests/integration/test_sse_long_poll.py` (2 tests);
  - `test_m1_api.py::test_cookie_secure_when_the_browser_used_https`;
  - `test_core.py::test_origin_check_several_origins`.
  - Frontend typecheck, lint and 31 vitest tests pass.

### 2026-12-11: Push to GitHub and folder upload (owner request, ADR 0020)
- **The request.** The owner asked where to add a repo or a folder, and for a push option in the frontend.
- **Backend:**
  - `POST /api/v1/sessions/{id}/push` and worker op `push` (`Workspace.push_branch`). The steps:
    - commit a checkpoint;
    - `git push <https url> HEAD:refs/heads/<branch>` from a short-lived container with network;
    - no force push.
  - URL and branch checks.
  - The token is handed over once (a Redis GETDEL key, 120 s) and reaches git through GIT_ASKPASS.
  - Failure messages for: access refused, branch already exists, not found, host unreachable.
  - `/auth/me` gains `has_github_token`.
- **Frontend:**
  - `push-dialog.tsx`, with buttons in the Changes tab and the session menu;
  - `lib/zip.ts` (browser zip with CompressionStream deflate, no new dependency);
  - a folder picker in the new-project dialog;
  - tabs renamed "GitHub repo / Folder or zip / Template";
  - "Add a project" always shown on the home page.
- **Tests:**
  - `tests/integration/test_push.py` (2), `test_core.py::test_push_links_and_errors`, `frontend/tests/unit/zip.test.ts`
    (4);
  - a browser-made zip passed the sandbox's `safeunzip.py`;
  - screenshots `home-*`, `new-project-folder-*` and `session-push-*`, checked at both sizes and in both themes.
- **Not done.** A real push to GitHub has not been tried: that needs the owner's repository and token.

### 2026-12-11: Provider API keys from the Settings page (owner request, ADR 0021)
- **The request.** The owner asked for a way to add their own API keys in the frontend.
- **Backend:**
  - new `app/core/keystore.py`: Fernet encryption with a key derived from `APP_SECRET_KEY`; saved in the `settings`
    row `provider_keys`; `stored_env` lays saved keys over `os.environ`; reloaded at most every 5 s;
  - new `app/api/keys.py`: `GET /settings/provider-keys`, `PUT` and `DELETE /settings/provider-keys/{name}`. Only
    keys used by `models.yaml` endpoints are listed or accepted;
  - the registry reads keys through `stored_env`. Turns, the models API, `/auth/me` and evaluations reload the keys
    first;
  - new dependency `cryptography` 51.0.1.
- **Frontend:**
  - `components/settings/provider-keys.tsx`: per-key status (saved here, from `.env`, cannot be read, not set) and
    the last 4 characters only; Add / Replace with a password field; two-step Remove;
  - hooks `useProviderKeys` and `useSetProviderKey`; the old list of `.env` instructions is replaced.
- **Tests:**
  - `tests/integration/test_provider_keys.py` (4), `test_core.py::test_keystore_encryption_and_overlay`; ruff, mypy
    and 26 related tests pass;
  - frontend typecheck, lint and 35 vitest tests pass;
  - a browser run on the live stack saved and removed a dummy key. The full value never appeared in the page;
  - screenshots `settings-keys-*` (both sizes, both themes), made with made-up last-4 values.
- **Full backend suite not rerun.** Drive C: is nearly full, which makes the sandbox tests fail for reasons unrelated
  to this change (see the push entry above).

### 2026-12-12: Key check, OpenAI key out, open models first (owner request; Models page setting, no file change)
- **Key check.** One short call per endpoint and per key: Anthropic (Opus, Sonnet, Haiku 5.5, Fable 5.2) and all
  three NVIDIA keys (15 calls) work. The Anthropic key rejected on 2026-12-11 has been replaced. OpenAI answered
  "no credits remaining". NIM GLM-5.3 Flash took about 336 s on every key (over the 180 s first-chunk limit).
- **OpenAI.** The owner commented out `OPENAI_API_KEY` in `.env`; `api` and `worker` were recreated (no job running),
  so GPT-5.5 endpoints are skipped as "not set".
- **Routing.** The owner wants Claude used only as the frontier tier. Saved as Models page overrides (`settings` row
  `routing`, hybrid profile), not in `models.yaml`: planner, planner_deep, reviewer, reviewer_lite, advisor,
  devops_executor, ask and checker_deep now list open models first and a Claude model last, as a fallback when no
  open endpoint is usable. Picked today: Kimi K3.1 Pro (planner, reviewers, advisor, checkers), Nemotron 3 Ultra
  (devops), MiniMax M3.1 Flash (ask, open executor), Nemotron 3.5 Lightning (intake, small, judge). Claude stays
  first only for `frontier_executor` (R2 risky tasks and escalation) and `rescue` (Fable 5.2).
  "Reset to defaults" on the Models page undoes it.
- **Watch:** Kimi gave invalid advisor output twice in the 2026-12-11 live run; it now also plans and reviews.

### 2026-12-12: Live evaluation on free open models, fixes, LM Studio and session delete (owner requests)
- **Evaluation.** Ten tasks (`T01`-`T10`, todo API and humanize), `open_only` profile, NVIDIA free tier, USD 0.
  Reports: `docs/eval_reports/2026-12-12-live-ats5f9.md` (T01-T04, T10) and `2026-12-12-live-qm0t1r.md`
  (T05-T09). **Hidden tests passed on all 10.** The agent's own checks passed on 9; T02's failed (see below).
  Escalations: 0-3 per task. Time: 410-1806 s per task (429s, 503s and stalls on NIM cost most of it).
- **Found and fixed (each with tests):**
  - 73dea56: masking hid tool results the model had not seen yet (5 reads in one step, 2 hidden before the model's
    turn), which led to an endless re-read loop (T02).
  - 0977b91: the loop detector counted re-reads of masked output as a loop (T04). Masked and compacted calls are now
    forgotten.
  - 3426acb: E7's reason now names the last error (a 429 reads differently from broken tool calls).
  - b62fd89, ADR 0023: an open model in a frontier role got the 150k frontier token budget and was stopped one step
    before finishing (T02 sub-task 2 on Nemotron 3 Ultra).
  - b56fb48 and a165d59: a run's model that another call had already marked unhealthy gave "No model is available
    for the planner role. Add an API key"; it is now `model_unavailable`, so the planner moves to the next model.
    A pinned model with no key is still `no_model_available`.
  - 0f7a3ff, ADR 0024: a 429 on every NVIDIA key is now waited out (first key ready again, or Retry-After) for up to
    60 s per endpoint, instead of five short backoffs and a switch to a slower or paid model.
  - 1cecffb: the intake prompt says what each risk tag means (small models missed `crypto` on a password-hash login).
  - 26a8986, ADR 0025: the owner's humanize chat ("add a percentage() function") ran 29 steps on MiniMax without an
    edit: it read `number.py` about 11 times, used up the 240k budget twice, and the task ended on paid Claude Sonnet
    (USD 0.08). Masking kept only the newest 3 results, so files read 2 steps earlier were hidden, and each re-read
    used a new offset/limit, so the loop detector never saw a repeat. Now the newest view of each part of each file
    stays whole (up to 24k characters), and the 5th read of the same lines with nothing changed is E4.
- **LM Studio (ADR 0022, 59607f6, 4932af1).** Model `lmstudio-local` = Qwen3-4B-Instruct-2507 (lmstudio-community
  GGUF, Q4_K_M) on the owner's laptop (RTX 2050 4 GB), `LMSTUDIO_API_BASE=http://host.docker.internal:1234/v1` in
  `.env`. A context overflow (LM Studio's own load setting) moves the call to the next model.
  Routing overrides (Models page): intake, small and judge list `lmstudio-local` first, then Nemotron 3.5 Lightning
  and GLM-5.3 Flash (hybrid: then Claude Haiku). Intake check, 9 requests through the real prompt: valid JSON every
  time, 1.3-6 s, same decisions as Nemotron Lightning.
- **Session delete (c6ef976).** A trash button on each session row in the sidebar (hover or focus on desktop, always
  shown below 900 px), with a confirm dialog; deleting the open session goes back to `/`. Unit tests in
  `frontend/tests/unit/session-list-delete.test.tsx`. **Screenshots still missing**: the app needs a login, and
  `ADMIN_EMAIL`/`ADMIN_PASSWORD` are empty in `.env`; waiting for the owner.
- **Open items (not changed):**
  - The planner tags ordinary API work `public_api`, so rule R2 sends it to the frontier executor: paid Claude in the
    hybrid profile. Owner decision needed (tighter tag rules, or R2 without `public_api`).
  - Intake on both small models does not tag a stored-field rename with a migration as `migration`. A backstop on
    the diff (files under a migrations folder) would need a design change.
  - T02's logic check could not write valid tests, so its own checks failed although the hidden tests passed.
  - NIM's free tier: many 429s and 503s; Kimi K3.1 Pro stalls; GLM-5.3 Flash takes ~336 s to first byte.
  - The UI does not show a rate-limit wait (no caller passes `on_retry`); a waiting step looks like a slow step.
- **Uncommitted, not ours:** `backend/app/agent/prompts/checker_confirm.md` has a whitespace change made outside this
  session; left as it is.

### 2026-12-12: A review that ran out of tokens while reasoning is asked again with more room (owner request)
- **What the owner saw.** Pagination (`01M9MMXH…`) and API-key auth (`01M9MP15…`) both passed their tests and logic
  checks, but each ended with "The review could not run (InvalidModelOutput)".
- **Cause.** Since the Models-page override, Kimi K3.1 Pro reviews first. The review call is capped at 2000 tokens
  (`orchestrator.py`, sized for Claude Sonnet). Kimi's hidden reasoning counts against that cap: both calls used exactly
  2000 reasoning tokens and returned no text. The retry in `_utility_call_once` added a "did not match the schema" note
  and sent the same 2000-token cap again, so it failed the same way. MiniMax M3.1 Flash as checker did the same at 8000.
- **Fix (`session_turn.py`).** `reasoned_out()`: a schema call with no text and no tool calls but reasoning tokens ran
  out while thinking. Its retry is the same messages with `retry_budget()` = 4x the cap, at least 8000, at most the
  model's `max_output` (Kimi: 2000 -> 8000). Covers every one-shot call (reviewer, checkers, advisor, judge, intake).
  FakeModel step `reasoning: N` (the model needs N tokens of thought; a cap of N or less gives reasoning only).
- **Tests:** `tests/unit/test_reasoned_out.py` (3); integration
  `test_logic_check_scenarios.py::test_a_review_that_ran_out_while_reasoning_is_asked_again_with_more_room` (script
  `review_reasoned_out`). Ruff, format, mypy (98 files) and 366 unit tests pass; the 4 logic-check scenarios pass.
  `test_session_flow.py` + `test_m7_scenarios.py`: 17 passed, 4 failed and 1 error in a run beside a live session
  (Docker "No such exec instance", RPC timeouts; drive C: had 276 MB free); those 5 passed when rerun alone.
- **Also seen, not changed:** a 98-minute pause in `01M9MP15…` (08:44-10:21 UTC) with no worker log lines for it
  (machine or Docker asleep?); `pip install -e .` by the executor leaves `src/*.egg-info` in the change set.

### 2026-12-13: QA pass, file reading, frontier spend (owner requests; ADR 0026, ADR 0027)
- **Owner asks:** find and fix bugs as a QA tester; make the agent read files correctly and not get stuck; lower
  frontier spend and suggest free API keys.
- **Read loop (ADR 0026).** The database showed MiniMax re-reading the same file 7-13 times per run. `read_file`
  passed its output through `truncate_for_model`, which drops the middle (`number.py`, limit 560: 10,035 characters
  with a hole), and the loop detector and pinning counted the requested range, not the lines shown. Now a long window
  ends at a whole line with `[lines a-b of n; call read_file with offset=b+1 for more]`, and both count the lines shown.
- **Frontier spend.** About $0.60 of the Usage page's $0.74 "frontier" was demo-mode `fake-frontier` prices (Dec 9
  evaluations). Real paid spend: $0.137 Sonnet, $0.0007 Haiku, all from the humanize chat. The chain: re-reads
  (fixed above), then E5 twice, the advisor, Kimi unreachable (NIM 503), and E7 found no other model, so Sonnet ran.
  - The Usage page leaves out `fake-*` calls in live mode.
  - `nemotron-3-ultra` (free on NIM) is now the last hybrid `open_executor`.
  - The `open_only` session policy keeps a session off paid models entirely.
  - Free API suggestions given to the owner: OpenRouter `:free` models (key already wired) and Gemini's free tier
    (already wired; trains on data, small roles only).
- **Fixed by me (backend), each with tests:**
  - `/plan` followed by Shift+Enter was not recognised (the command was split on a space only).
  - `/test`, `/review` and `/compact` ran as empty build turns. They now do their own job (ADR 0027).
  - Double-submit: two Approve, Resume or Retry clicks, or two messages, could start two turns. Now the session row
    is locked and the status is claimed atomically, and the second request gets 409.
  - Resume after a Stop re-ran the intake and the planner. It now reopens the stopped task and its plan.
  - A Stop or an error outside the executor loop left the task and run "running". Both are now closed.
  - Retry and Resume reused the first attempt's start time, so the 30-minute limit fired at once.
  - One-shot calls (intake, judge, advisor, review, logic check) ignored the task, session and month budgets.
  - A retried private import lost its token (GETDEL on the first attempt).
  - `Idempotency-Key` on new sessions did nothing.
  - Worker: one failed heartbeat replaced the job's result, and one failed result write killed its slot.
  - The event coalescer's `flush()` could cancel an emit that was in flight.
  - A cursor with the wrong number of parts gave a 500.
  - Changing `ADMIN_EMAIL` made a second admin. The first is now renamed, and other accounts are locked.
  - `clean_tasks` could give two tasks the same key.
  - The logic check counted a re-run case that errored as a violation.
  - A Stop during compaction after `context_too_long` was reported as a context problem.
  - Ruff failed on the owner's comment edits in `api/middleware.py`, `health.py` and `pagination.py`. Their format is
    fixed and their text is kept.
- **Fixed by the frontend fixer:** 10 bugs, including an endless POST loop on 409, Revert ignored while running,
  Save re-enabling disabled endpoints, an old budget error opening the dialog, an open redirect on sign-in, and the
  draft lost at 1280 px. Vitest: 52 tests.
- **Fixed by the LLM fixer:**
  - frontier_only budget and profile routing, and the eval response cache.
  - `checker_deep` falling back to a cheap model, and 402 "no credits".
  - Stale routing overrides causing a `KeyError`, and the last rate-limit wait not followed by a call.
  - A stopped LM Studio was retried for about 40 s. It now moves to the next model at once.
  - An eval item now stops at the run's cost cap.
- **Fixed by the sandbox fixer:** push isolation, search on secret files, Undo after the agent's own commit, policy
  bypasses, a stopped container on exec, merge directory owner, symlink hashes, the cut-line marker, secret pathspecs
  in diffs, and per-operation maintenance containers. `sandbox/agent-tools/fileops.py` changed, so the sandbox image
  needs a rebuild.
- **Added later the same day (owner request "include these free models"):**
  - Nemotron 3.5 Super VL 120B (`nvidia/nemotron-3.5-super-vl-120b-a12b`, free on NIM). VERIFY done live: listed by
    NIM, tool-call round trip through LiteLLM with thinking on (0.8 s) and off (2.4 s), then through the app's own
    client (streamed tool call 2.0 s; `reviewer_lite` with thinking off 0.6 s; $0). Context is entered as 262k:
    about 1M comes only from a third-party listing. Bound as the last open fallback, and before Claude Haiku in
    hybrid `ask`, `reviewer_lite` and `checker` (ADR 0027).
  - Kimi K3.1 Pro and MiniMax M3.1 Flash were already in the registry. Kimi `reasoning_effort: low` (owner's
    sample) is not set: LiteLLM refuses the named parameter for `nvidia_nim`, and sent in the body it made no
    measurable difference (Kimi's NIM queue was full or 429 during the probes). Kimi reasons only ~130 tokens on a
    small question by default.
  - NIM answers 400 "DEGRADED function cannot be invoked" while a model's host is down (MiniMax M3.1 Flash all
    day). It was a bad request and failed the task at its first step. It is now an endpoint error.
  - An interrupted evaluation run left its sessions "running" for good (they have no job of their own). They are
    now marked interrupted with the run. Three such rows from 2026-12-09 are still in the live database (two
    "Eval T01", one "Filter Todo State via Query Parameter"); they were not changed.
- **Tests:**
  - Backend unit: 439 passed, 2 skipped. Mypy is clean (99 files). Ruff and format are clean.
  - Frontend: lint and typecheck clean, 52 Vitest tests passed.
  - Integration (after the image rebuild): 101 passed, 2 failed in 565 s. Both fixed and re-run (5 passed):
    `test_provider_keys` (the fixture did not clear `LMSTUDIO_API_BASE` from `.env`) and
    `test_server_commands_test_review_compact` (the FakeModel's default script answered the reviewer in plain
    text; the test now uses `turn_review.yaml`). The eval and worker restart tests after the queue change: 6 passed.
- **Live end-to-end check (owner request; `open_only`, $0).** Request on the humanize project: "Add a
  percentage(value, precision=1) function that returns '25.6%' for 0.256. Export it from the package and add tests."
  - First try (before the fixes above): intake asked for a plan for this one function, and MiniMax's DEGRADED 400
    failed the task. A 35-minute stall (04:11-04:47 UTC, no logs, heartbeat stopped, no restart) looks like the
    Docker VM was paused (host sleep). It is not proven: `docker events` did not keep that window.
  - Second try (session `01M9PWQD35T7ZWSY1PQM20Q91B`, 17 minutes): intake chose one task. MiniMax was down, so the
    task moved to Kimi. After 7 steps Kimi's NIM queue stayed full, so E7 switched to Nemotron 3 Ultra.
    - Nemotron 3 Ultra made the tests pass. The logic check then found that `percentage(0.245, 0)` gave '24%'
      (float rounding).
    - Fixing that used up two runs' 240k-token budgets (E5), and a third run finished it in 4 steps.
    - Result: the function is in `number.py`, exported in `__init__.py` and `__all__`, with 12 test cases. The
      project's 759 tests and the doctests pass.
    - Spend: 50 calls, 732k input tokens, $0 (about $3.01 at list prices).
    - Small flaws a lint would catch: a second `import math` inside the function, and blank docstring lines with
      trailing spaces. The sandbox has no ruff, so the verifier did not run a linter.
- **Open (owner decisions):**
  - The frontier_only planner is Opus only (eval baseline cost; the LLM fixer suggests Sonnet first).
  - Is NIM's 40 rpm limit per key or per model? VERIFY before changing the rate-limit bucket.
  - The `ca-tunnel` container auto-starts with Docker and exposes the app. Stop it when it is not needed.
  - Projects created from a template before this pass may have root-owned folders; a one-off
    `chown -R 1000:1000` in their volume fixes it (sandbox fixer's note; not done).
  - Three sessions from 2026-12-09 are stuck at "running" in the live database (see above). Mark them interrupted?

### 2026-12-13: Cost ladder, Claude Haiku for small tasks (owner request; ADR 0028)
- **Owner ask:** lower the cost of a task. When open models are rate-limited or fail, a cheap Claude model should
  take small tasks; costlier models only when needed; very small tasks should cost very little.
- **Built:**
  - A new role `cheap_executor` (Claude Haiku 5.5 in hybrid; free models only under open_only; `fake-small` in
    demo mode).
  - Small tasks go open → Haiku → Sonnet, with no Opus advisor call. A small task has at most `cheap_max_files` = 3
    files and is not hard, cross-module, risky or a new project.
  - E7 skips the advisor for every task size.
  - New trigger E9: when no open model is reachable at the start, the task goes to Haiku (small) or Sonnet. Before,
    it failed with "no model available".
  - The settings are in `routing.yaml`; the Models page labels the new role.
- **Tests:** backend unit 448 passed (2 skipped); integration 106 passed, 0 failed (8 min 21 s), with 3 new
  scenarios in `test_cost_ladder.py`; frontend 52 passed; ruff, format, mypy, lint and typecheck clean.
  - Six fake scripts that pin the old frontier path (m7_advise, churn, escalate, judge, model_down, rescue) now use
    medium tasks (5 files).
- **Live (hybrid, each task capped at $0.50 by env in a one-off container):**
  - Test A, free models as they were: MiniMax was down and Kimi's queue was full, so Haiku did the task.
    $0.0041 in total.
  - Test B, all NIM endpoints parked: everything ran on Haiku. $0.0071 in total, 1.4 min.
  - Both passed with correct code.
  - The executor's tokens on Sonnet would have cost 17-18× more. The Dec 12 Sonnet run ($0.137) would have cost
    $0.0072 on Haiku.
  - Report: `docs/reports/2026-12-13-cost-ladder.md`.
- **Owner decision (2026-12-13):** the hybrid planner stays on Sonnet. Do not put free or cheap models (Haiku) in
  front of it.

### 2026-12-13: Repository-aware intake (owner request; ADR 0029)
- **Owner ask:** the intake JSON (type, risk, files, scope, needs_plan) should come from the code, not only from the
  wording of the message, without a frontier model on every request.
- **Built:**
  - The triage (`intake`) also returns `search_terms`.
  - New `agent/repo_scan.py`, a stdlib script run in the sandbox. It ranks candidate files by term matches in their
    content and path, finds importers, and cuts excerpts.
  - New role `intake_analyst` (DeepSeek V4.1 Flash, GLM-5.3, MiniMax M3.1 Flash, Nemotron 3.5 Super VL, then Haiku;
    open_only without Haiku). It reads the excerpts and returns `IntakeAnalysis`.
  - `finalize` rules:
    - drop paths that are outside the project, secret, folders or missing;
    - count files without docs;
    - set `cross_module` at 3 or more modules;
    - add path risks;
    - apply the type and plan rules.
  - Depth by code: questions and plan mode stop after the triage, a one-file low-risk fix stops after the scan, and
    every other change gets the analysis.
  - The task gets `cross_module` and `files_hint` from the result; the planner's map lists the same files first.
  - New setting `INTAKE_ANALYSIS` (in `.env.example`); the Models page labels the role.
- **Tests:**
  - Full backend suite 578 passed, 2 skipped (9 min 23 s) before the live fixes.
  - After the fixes: unit 471 passed; intake, session-flow and cost-ladder integration 15 passed.
  - ruff, format, mypy (101 files), frontend lint and typecheck clean.
  - New: `tests/unit/test_intake_analysis.py` (23 tests), `tests/integration/test_intake_scenarios.py` (2), and
    scripts `intake_corrects` and `intake_noplan`.
- **Live (hybrid; one-off container, model health in memory, nothing written to the database):**
  - The 10 evaluation tasks were run four times. The predicted files were compared with each reference solution.
  - Total paid: about $0.01, all on the Haiku triage, because NIM GLM-5.3 Flash timed out, adding about 50 s.
  - Run 1: all files in 7 of 10. Fixed: phrases now split into words, folders are dropped, docs are not counted, and
    the output limit is 4,000.
  - Runs 2 to 4: all files in 10 of 10, with one extra file in T03 in one run.
  - Risk tags were tightened in the prompt (`public_api`, `data_deletion`, `concurrency` definitions). Final tags:
    T04 auth, security, public_api; T10 migration; none elsewhere.
  - NIM MiniMax M3.1 Flash was DEGRADED (400) in run 1 and Nemotron Super VL answered; later runs used MiniMax.
    DeepSeek and GLM-5.3 have no key here.
- **Open:**
  - Risk tags vary between runs more than files do. A labelled set larger than the 10 tasks is needed to tune them.
  - The review still takes risk from the task's tags, not from the diff.
  - No screenshots yet of the Models page label (one string in `routing-card.tsx`).
  - The triage waits about 50 s when NIM GLM-5.3 Flash times out before Haiku answers (not new).

### 2026-12-13: No plan for small tasks (owner request; ADR 0030)
- **Owner ask:** skip planning for small tasks. The planner stays on Sonnet (owner decision of the same day).
- **Built:**
  - `session_turn.plan_skip_note`: when the intake asks for a plan and the task is small, the plan is dropped and a
    note is added to the intake's adjustments (log `turn.plan_skipped`). Plan mode, chosen by the user, still plans.
  - "Small" is `router.small_task`, the same test as the cheap executor's (ADR 0028): at most `cheap_max_files` (3)
    files, not hard, cross-module, risky or a new project.
  - It runs after ADR 0029's own plan rule, and only while a plan is still asked for, so the same skip is not noted
    twice.
  - Setting `skip_plan_small_tasks: true` in `routing.yaml` (schema regenerated).
- **Tests:**
  - New unit test `test_a_small_task_is_not_planned`; new scenario `m30_small_noplan` with integration test
    `test_a_small_task_runs_without_a_plan` (no Plan row, no planner run, one open_executor run, code fixed).
  - `m7_plan` now uses a 6-file task.
  - Backend unit 472 passed, 2 skipped; ruff, format and mypy clean.
  - Full integration suite 109 passed, 0 failed (10 min 17 s).

### 2026-12-14: Vercel site answered 502 on every API call; tunnel refresh script (owner request)
- **Symptom.** The Vercel production page loaded, but every `/api/*` request answered 502, so nobody could sign in.
- **Cause.** The Cloudflare quick tunnel (ADR 0019) was gone.
  - The first address worked from 2026-12-11 16:22 to 22:07 UTC. The PC was then offline overnight, and on
    2026-12-12 05:50 Cloudflare answered `Unauthorized: Tunnel not found`.
  - On 2026-12-13 02:58 a container restart gave a second address. It worked about 2 hours and died the same way at
    04:47. Vercel never had that address.
  - The container stays "Up" and retries forever (1,876 errors), so `docker ps` looked healthy.
- **Fix.**
  - New `scripts/vercel-tunnel.sh` (Git Bash):
    - `status` shows the tunnel address and its healthz, warns when Cloudflare has deleted the tunnel, and shows
      production's healthz through Vercel;
    - `refresh` restarts `ca-tunnel` and waits for the API to answer through the new address. It then sets
      `BACKEND_ORIGIN` (`vercel env add --value --force --yes`) and redeploys the live production deployment, so
      local or unpushed changes are not shipped. Last, it checks production.
  - Ran `refresh`: 1 min 37 s, including a 52 s Vercel build.
  - `docs/deploy.md` (step 3 and the failure mode) and ADR 0019 (consequences) are updated.
- **Checked on production through Vercel after the fix:**
  - page 200, healthz 200;
  - `/auth/me` 401 and `/sessions` 401 before sign-in;
  - sign-in with a foreign `Origin` 403;
  - sign-in with the Vercel `Origin` and a wrong password 401 `invalid_credentials`, which shows the API's password
    check was reached.
- **Not fixed (owner decision).** The quick tunnel will break again the next time this PC sleeps. A fixed address
  needs either the ADR 0018 server, or a named Cloudflare tunnel on an account with a domain.

### 2026-12-13/14: Live QA run, then a done check and a faster check model (owner requests; ADR 0031)
- **QA run** (owner asked for a whole-project test): evaluation runner, hybrid profile, cap $1, tasks T03, T07 and T08
  copied into a scratch dataset. Report: `docs/eval_reports/2026-12-13-live-v2yrz1.md`.
  - All 3 resolved by the hidden tests. $0 paid; $0.31 at list prices (about $4.26 if every call were frontier).
    105 calls, 652k input and 83k output tokens (64k of it reasoning).
  - T03: MiniMax executor, 16 steps; own checks passed; 16 min. Kimi's logic check took 7 min of that.
  - T07: no plan (the code analysis overrode the triage's plan request, correctly: a 2-file change). Executor 13
    steps in 3.5 min. The 80-minute gap in its review was the PC asleep (Windows event log), not a bug.
  - T08: hidden tests pass, but its own checks were cut off by the evaluation's 1,800 s limit. MiniMax's tests
    passed by about step 34 of run 1. It never called `finish`, hit E5 (240k tokens) at step 37, and the restart
    spent 27 steps checking again, about 15 of them reading typer's source in site-packages. 64 calls and 479k
    input tokens: 73% of the run's tokens.
- **Fixes (ADR 0031, owner said "continue" to both):**
  - Done check in `agent/loop.py`. It starts at the first passing test run after the last file change. After
    `done_check_steps` (3) idle steps a note asks for `finish`. After 3 more the run ends as finished and the
    system's checks run. An E4 or E5 stop in that state also ends as finished.
  - `bash` now records test runs (`runtime.runs_tests` and `parse_test_output`), so pytest run through bash counts.
  - `executor.md`: finish once the tests pass after the last edit; read a library's source only when an error
    points into it.
  - Nemotron 3 Ultra is first for `checker` and `reviewer_lite` (hybrid and open_only), with Kimi next. Median 29 s
    against Kimi's 83-173 s in `llm_calls`.
  - The owner's Models page override for hybrid `reviewer_lite` changed to
    `[nemotron-3-ultra, kimi-k3.1-pro, glm-5.3, claude-haiku-5-5]`. It was Kimi first; that value is in the ADR.
- **Tests:**
  - Unit: 481 passed, 2 skipped. New tests: 6 for the done check in `test_executor_loop.py`, 2 for bash test runs
    in `test_agent_parts.py`, 1 for the check order in `test_registry.py`. Ruff, format and mypy (101 files) clean.
  - Integration `test_agent_scenarios`, `test_session_flow`, `test_intake_scenarios`, `test_m7_scenarios`,
    `test_cost_ladder` and `test_logic_check_scenarios`: 39 of 40 passed.
    `test_a_loop_gets_one_fresh_restart` failed once in the group run (sandbox `fatal: : not a valid SHA1`) and
    passed alone. Its script runs no tests, so the done check cannot affect it.
- **Not live yet:** the api and worker images still run the old code and `models.yaml`. The done check and the new
  checker order apply after `docker compose up -d --build api worker`, which was not done while the app was in use.
  The `reviewer_lite` override is in the database, so it applied at once.
- **Open:**
  - Not measured: whether Nemotron 3 Ultra finds as many real bugs as Kimi in the logic check. A later evaluation
    should compare them.
  - The hybrid `planner` override lists Kimi first, which differs from the owner's 2026-12-13 decision that the
    planner stays on Sonnet. Not changed, for the owner to decide.
  - `lmstudio-local` is first for intake and small, but LM Studio is not running (port 1234 refused). Each such call
    loses 0.1-4 s before the next model.
  - NIM: 40 requests a minute per key (MiniMax hit it), and no prompt caching, so every step pays its full input.
  - No live end-to-end test through the HTTP API with the rebuilt images yet.

### 2026-12-14: Percentage task on humanize never finished (owner request; ADR 0032, 0033, 0034, 0035)
- **Symptom (owner's screenshot).** Session "Stopped", no files changed, MiniMax M3.1 Flash 23 calls. The last
  command was `pip download humanize --no-binary :all:`, which hung 120 s before the owner pressed Stop.
- **Cause 1, file views (ADR 0032, commit cd393e4).** Run 1 was stopped as a loop (E4, "number.py was read 5 times"):
  - a newer read hid every older view it touched, even when it covered only part of it;
  - any overlap counted as a re-read, even one shared edge line;
  - the 24k-character budget for whole file views could not hold `number.py` and its tests together.

  The fresh restart then fetched the package from PyPI, against prompt rule 7.

  Fix: an older view stays unless newer reads cover all of it; a re-read needs half of the lines seen before;
  `MASK_FILE_KEEP_CHARS` is 40,000; prompt rule 7 says not to download the project or its upstream source.
- **Cause 2, worker after a sleep (ADR 0033, commit dd81044).** The first live check was cut by the PC sleeping
  (12:08-13:08 IST, Windows Kernel-Power 42/107). After the wake, the janitor marked the still-running job
  interrupted (the wall clock jumped an hour), but its turn kept going. The Resume then started a second turn: two
  turns on one session, both making model calls (seen in `llm_calls`). Both were stopped.

  Fix: the janitor leaves out the jobs its own process runs. A heartbeat that finds its job no longer running cancels
  the handler, as a shutdown does.
- **Cause 3, reading without writing (ADR 0034, commit 792eff8).** In the second live check, file views stayed whole
  and no re-read stop came. MiniMax still read for 17 steps, then 20 more after the restart (translations, `git log
  -S percentage`, `git fsck`, the pip cache), and wrote nothing until E5 twice.
  - In every finished live executor run the first change came by step 6 (table in the ADR).
  - Fix: an executor run with no change after 8 steps gets one note to make the change now; prompt rule 2 says do
    what the task asks and no more.
  - In that session the advisor's plan got Kimi K3.1 Pro to change the 3 files in one step. NVIDIA's queue then
    refused Kimi ("router policy class default queue"). Nemotron 3 Ultra took over: 6 new tests and 769 project tests
    passed, and the system's setup and test checks passed.
  - The logic check then failed with docker `NotFound`, which was my doing: I ran the integration suite at the same
    time, and `test_sandbox.py`'s janitor test removed every session sandbox on the host. Fixed in commit 42352ea: the
    test keeps the other sessions. The janitor still removes every import container.
  - The agent's diff is right, but its summary says `percentage` was added to `__all__` in `humanize/__init__.py`,
    and it was not. `humanize.percentage` works; `from humanize import *` does not include it.
- **Tests.**
  - Unit: 492 passed, 2 skipped.
  - Integration (`-m "not live"`): 110 passed, including the new queue test.
  - Ruff, format and mypy (101 files) clean.
  - `test_sandbox.py` run alone fails 2-4 timing tests (concurrent worktree, command timeout, merge conflict) on the
    committed version too. They pass in the full run.
- **Live result with all fixes** (session `01M9SWD180R9TTBV6YMWGBE9EM`, open_only):
  - Done in 30 min, $0, 42 calls, no frontier model.
  - MiniMax got the note at step 8 and wrote `number.py` at step 11, `__init__.py` (with `__all__`) at step 16 and
    the tests at step 18. E5 at step 20. The restart installed the test extras, the tests passed at step 12, and the
    done check ended the run 6 steps later.
  - Setup, tests and logic check passed. The code uses `format(value, ".{p}%")` and handles the locale's decimal
    separator and NaN/inf.
  - The owner's Retry of the NotFound session (09:05) also finished: MiniMax, 15 steps, `__all__` added; setup, tests
    and review passed; the logic check was skipped (its tests were not valid).
- **Cause 4, the sandbox gone (ADR 0035, commit b8f6b25).** The owner asked for a fallback instead of "The turn failed
  with an internal error (NotFound)". The sandbox manager now records how it made each container. A command or file
  copy that gets 404 makes the container again with the same arguments and the same project volume, then retries. A
  container removed on purpose is not made again.
  - Checked against real Docker in the worker: after `docker rm -f`, the same `Container` object ran `exec` and
    `exec_stream` in a new container, and a file on the volume was still there.
- **Vercel, checked after the fixes** (read-only Playwright run on production, scratchpad `vercel-smoke`):
  - tunnel and production healthz 200;
  - sign-in through the form, cookie httpOnly, secure, SameSite=Lax;
  - `/`, `/projects`, `/models`, `/usage`, `/settings` and `/evals` all 200;
  - a running session's live events through Vercel: first response 1.5 s, 185 events;
  - screenshots look right.

  The only console messages are four 401s that the sign-in page gets before sign-in (`/auth/me`, `/sessions`,
  `/projects`). They are expected and not shown on screen.
- **Deployed:** api and worker rebuilt from the working tree at b8f6b25. This also made ADR 0031 (done check, Nemotron
  first for checks) live. Commits cd393e4, dd81044, 42352ea, 792eff8 and b8f6b25 are on local `main`, not pushed. The
  backend fixes do not need a push for Vercel, because Vercel reaches this PC's API through the tunnel.
- **Open:**
  - `lmstudio-local` is still first for intake and fails each time (LM Studio is not running), then Nemotron
    Lightning answers. It costs about 5 s per session. Remove it, or start LM Studio (owner decision).
  - The integration tests still remove every `ca-imp-*` import container. Do not run them while the app imports a
    project.
  - With the note, MiniMax's first run still reaches E5 (240k tokens) at step 20 on this task, because each step
    carries about 14k tokens. The restart finishes the work.

### 2026-12-14: Usage page did not show live usage (owner request; ADR 0036)
- **Cause.**
  - The page fetched `/usage` once: no refresh interval, and focus refetch is off app-wide.
  - Its chart counted dollars only. Today's work was all on free open models (148 calls, 1.6M tokens, $0.00), so the
    day had no bar.
- **Fix.**
  - While the period includes today, the page refreshes every 10 s and on focus.
  - A "Live" line shows today's calls, tokens and spend and the time of the last update.
  - `by_day` carries tokens and calls per tier, and the chart has a Spend | Tokens | Calls switch.
  - `schema.d.ts` was regenerated. This also added routing settings from ADR 0028-0031 and 0034 that had not been
    regenerated before.
- **Checks.**
  - Integration `test_m8_api.py` and `test_token_efficiency_api.py`: 6 passed.
  - vitest 52 passed. ESLint clean. `tsc` shows only the two `LayoutProps` errors that need `next build` types
    (pre-existing).
  - New assertions in `cost-models.spec.ts`, not run: the browser suite needs the demo stack, and the owner's stack
    runs live.
  - Read-only Playwright check on the local app:
    - live line correct;
    - `/usage` refetched within 12 s;
    - Tokens and Calls tables match `llm_calls` (today: open 1,610,242 + small 17,805 tokens; 137 + 11 calls).

    Screenshots `docs/screenshots/usage-*` at 1440x900 and 390x844, light and dark, checked (one retaken after the
    toggle's colour transition).
- **Deployed locally** (api, worker, web rebuilt). The Vercel frontend gets it only after `main` is pushed. The API
  side already reaches Vercel through the tunnel, and the old frontend ignores the new fields.

### 2026-12-14: Vercel site down again after a sleep; `vercel-tunnel.sh watch` (owner request)
- **Cause.** The PC slept 10:30-11:36 UTC (Power-Troubleshooter event 1). Cloudflare deleted the quick tunnel, so
  every `/api/*` request on Vercel answered 502. This is the fourth time (12-12, 12-13, 12-14 twice).
- **Fixed now.** Ran `scripts/vercel-tunnel.sh refresh`: new tunnel, `BACKEND_ORIGIN` set, production redeployed
  (1 min), healthz 200. The read-only Playwright check through Vercel passed: sign-in, all screens, live events
  (220).
- **New:** `scripts/vercel-tunnel.sh watch` checks every 60 s and refreshes when cloudflared logs "Tunnel not found",
  or after 3 failed checks. Tested with a 1 s interval and `WATCH_DRY_RUN=1`:
  - a healthy tunnel stays quiet;
  - a missing container triggers at the 3rd check;
  - a container whose log ends in "Tunnel not found" triggers at the 1st check.
- **Owner decision, open:** what keeps `watch` running (a task at Windows sign-in), and whether the PC should not sleep
  while plugged in. A fixed address (named Cloudflare tunnel with a domain, or the ADR 0018 server) would remove the
  redeploys.

### 2026-12-14: QA pass of the Vercel site, every screen and control (owner request; ADR 0037)
- **How.** A Playwright script, run in the Playwright image against `https://hybrid-agent-sigma.vercel.app`, checked:
  - signed out: the sign-in redirect, the disabled Sign in button, a wrong password, sign-in and cookie flags;
  - API reads;
  - every screen in light and dark at 1440 and 390 px (home, projects, project, session, models, usage, evals, eval
    run, settings, an unknown address, a deleted session);
  - the controls: sidebar links, Ctrl+K, `?`, Ctrl+B, session search, project picker and General chat, the New
    project tabs, the session panel tabs (Changes, Files with Monaco, Terminal, Tasks), the cost chip, the session
    menu, the push dialog, the transcript export, the Usage switches and filters, Models and routing, the New run
    dialog (not started), the eval report, the Settings theme, the theme toggle and sign-out.

  It recorded console errors, page errors, failed requests and HTTP >= 400 for each step. Nothing was created or
  changed on the server, except the sign-in and a theme setting that it set back.
- **Found and fixed:**
  - **A chat answer lost to reasoning showed "Done" with no reply** (ADR 0037). MiniMax M3.1 Flash as `ask` spent its
    8,000-token limit on reasoning: 8,061 reasoning tokens, 0 output. The loop ended the run as finished with an empty
    summary.
    - First fix: an empty reply was asked again once, with more room when the model had reasoned.
    - **Live check of that fix** (same request, General chat, ask, session `01M9TSD9EE2Z6X1PWANM8PGP25`): MiniMax
      reasoned 8,077 tokens (264 s), then 16,133 on the retry (681 s; 16,000 is its own limit), and still wrote
      nothing. The session ended with the error card after 16 minutes, at $0.
    - **Second fix (ADR 0037 revised):** an ask answer lost to reasoning ends that run at once, and the next `ask`
      model takes over (up to 3 models). The session shows "Switched to {model}: {model} wrote no answer (...)".
      The `empty_answer` error card with Retry shows only when no other model is left. The planner treats
      `empty_answer` like `model_unavailable` and moves to its next model. An executor run still gets one retry with
      more room, then the nudge. The FakeModel now gets the same output limit as a live call, so tests can reproduce
      a model that reasons out.
  - **Evaluation sessions cut off by their time limit stayed "running" for good.** `asyncio.wait_for` cancelled the
    turn before it set its status. `evals/runner.py` now sets the session to stopped ("timed out after N s"). Eight
    old sessions in the database still say running or waiting (all but one in eval projects, 9-13 Dec). They are
    not in the session lists, and were left as they are.
  - **The Models page scrolled sideways on phones** (the page was 1,013 px wide at 390 px). An `sr-only` label in the
    table escaped the table's scroll box, which had no positioned ancestor. The table scroll boxes on Models, Usage,
    Evals, the eval run page and markdown tables are now `relative`.
  - **The command palette had no Usage, Models, Evals or Settings.** Typing "usage" listed only sessions that matched
    the letters loosely, and Enter opened one of them. A "Go to" group now has the sidebar's five pages.
  - **An unknown address showed Next's default black 404**, ignoring the app's theme, with no way back. A new
    `app/not-found.tsx` shows the app's empty state and "Go to Home".
  - **A signed-in visit to `/sign-in` showed the form again.** It now goes on to `?next=` or Home.
  - **The New run dialog's profile labels rendered as two cramped columns** (the base `Label` is `flex` with
    `leading-none`). They are now one line of text that wraps.
- **Checked, not bugs:** Ctrl+B narrows the sidebar to a rail and does not hide it. The wrong-password message
  appears; the first script matched Next's empty route announcer, which is also `role="alert"`. The 404s on a
  deleted session's page are expected.
- **Seen, not changed:**
  - Sign-out only deletes the cookie. The token stays valid until it expires (stateless sign-in). A copied cookie
    still works after sign-out.
  - A deleted session's page asks for the session and its files twice (React Query's retry) before the "does not
    exist" card.
- **Windows Update restarted the PC at 16:55 UTC** during this pass (System log 1074, TrustedInstaller). Docker
  Desktop did not start again on its own, so the Vercel site answered 530 on `/api/*`.
  - Fixed by starting Docker Desktop. The stack's containers came back by their restart policy.
  - Then `scripts/vercel-tunnel.sh refresh` gave a new tunnel and redeployed production: healthz 200.
  - Owner decision, open: start Docker Desktop at sign-in (Docker Desktop setting "Start Docker Desktop when you sign
    in"), or the ADR 0018 server.
- **Tests:**
  - Backend unit: 498 passed, 2 skipped, with 4 new or changed tests in `test_executor_loop.py`.
  - Integration `test_m7_scenarios.py`, `test_agent_scenarios.py`, `test_session_flow.py` and `test_eval_runner.py`:
    36 passed. These include the new `test_a_timed_out_item_leaves_its_session_stopped` and two new ask tests: a
    switch to the next model, and an error when no model is left.
  - Ruff, format and mypy (101 files) clean.
  - Frontend: ESLint clean, `tsc` clean, vitest 52 passed.
- **Browser checks on the rebuilt local app** (api, worker and web rebuilt):
  - 18 of 18 checks for the fixes;
  - the whole sweep: 87 checks, 0 failed, and no console errors outside the two 404 checks.
  - Screenshots `docs/screenshots/{not-found,palette,models,eval-new}-*` at 1440x900 and 390x844, light and dark,
    checked.
- **Deployed:** the first backend fixes are live through the tunnel (api and worker rebuilt). The next-model change
  is not deployed yet: api and worker are rebuilt only when no session is running. The frontend fixes reach Vercel
  only when `main` is pushed (owner's decision).

### 2026-12-14: a new session starts with no project; a build request gets its own project (owner request, ADR 0038)
- **Problem (owner):** "When I start a new session and ask it to create a project for a Ludo game, it works on a project I
  already have." Home preselected the last project used (plan 7.4) and remembered it, so a new request went into that
  project. General chat, the only start without a project, could only answer.
- **Owner's choice:** "fresh, smart". No project is preselected. Questions get an answer. A request to build something
  new gets a new, empty project named after it. An existing project is used only when picked.
- **What changed:**
  - Home starts with "No project". "Open" on the Projects page, a project just created and `/clear` hand Home a
    project once (`homeProject` in the UI store).
  - With no project, the Mode picker shows. Ask answers only. Plan and build run the triage first, with a header that
    says no project is open. `new_project` makes a project from the blank template inside the turn (no queue wait),
    moves the session into it and continues there. The triage is reused, so there is no second call. Anything else is
    answered.
  - New event `session.project`. The transcript shows "Started a new project, *name*, for this request".
  - The sidebar has a "No project" group first (QA finding ask-chat-01). `GET /projects/chat` reads the workspace
    without creating it. The workspace is renamed "No project", and an old "General chat" is renamed when read.
  - Starter chips: "Build a Next.js todo app" moved to the no-project chips, because in a project it builds there.
  - Home no longer sends to another project while the picked one imports (QA finding build-session-01).

### 2026-12-14/15: Usage page "not updating"; a simpler Usage page (owner request; ADR 0039)
- **Finding:** the page was updating. A read-only browser check on the local app and on Vercel saw `/usage` fetched
  every 10 s, and today's calls went 258 -> 259 while we watched. API and database agreed (255 calls today at the
  time, 2.0M tokens). It looked stuck because the first tile was Spend, and today's work ran on free NVIDIA NIM
  endpoints (price 0 in `models.yaml`), so $0 is the real cost. The chart also opened on Spend.
- **Owner's ask:** keep the data as it is; make the layout and information simple and easy to understand.
- **What changed** (frontend only, `usage-page.tsx`):
  - Four main tiles: Model calls, Tokens, Spend, Tasks passed, each with today's part ("255 today", "$0.00 today
    (free models)").
  - The other seven tiles are behind "More figures" (collapsed). Nothing was removed.
  - A "Live · updated 12:06 AM" badge in the filter row replaces the live line.
  - The chart opens on Tokens, and its y-axis has round steps with the same decimals on every tick (QA pages-config-13).
  - By model has one Tokens column.
  - Phones: the tables' grid no longer widens the page, which used to scroll sideways by about 220 px (QA
    pages-config-02, ux-a11y-03).
- **Checks:** ESLint, `tsc` and vitest (58 passed, 3 new in `usage-axis.test.ts`) were run on a clean copy of HEAD
  plus these files, because QA fix agents were editing the working tree. The e2e "usage page" test was updated (it
  reached `main` in 58903fd) but not run: the stack runs live. Screenshots `docs/screenshots/usage-*` at 1440x900 and
  390x844, light and dark, were checked. No page or console errors, no sideways scroll.
- **Deployed locally:** `web` was rebuilt from that clean copy (`git archive HEAD` + the Usage files) and restarted
  with `--no-deps`. api and worker were not touched by this work. Vercel gets it when `main` is pushed (owner's call).
- **Seen, owner to know:**
  - Usage totals went down several times during the session (1,078 -> 1,031 calls), because deleting a session or
    project also deletes its `llm_calls` (plan 4.4 cascade). The owner's own "Email hoaxes" session was deleted
    from their Chrome at 18:31:52 UTC. ADR 0042 (QA fix round) keeps `llm_calls` after a delete; rows already gone
    cannot be restored.
  - Sessions with no project ran in Ask mode, which makes no tool calls (checked: 0 tool calls in today's three
    chats), so the right panel's Changes and Terminal were empty for them. Files and commands appear once a chat
    builds. ADR 0038's "build request gets its own project" is live once the worker is restarted.

### 2026-12-15: Cost cuts and a little more speed (owner request; ADR 0045)
- **Owner ask:** make it a little faster, but above all cut cost "as much as possible". Then: "why does it keep using
  the frontier model for each task in the current session".
- **Measured** (live use since 2026-12-12):
  - $0.22 paid in all; $4.86 at list prices, mostly the executor's input tokens.
  - NIM caches nothing for MiniMax or Nemotron 3 Ultra; Kimi on NIM caches 67%.
  - An executor call's input is mostly the fixed prefix. Its first change comes at step 6 on average, and 43% of
    steps follow it.
  - The logic check takes about 3.5 min, and 6 of 26 checks were inconclusive.
  - 20 MiniMax calls with 2-12k reasoning tokens took 38% of its executor time. NIM offers no control for that.
- **Why the frontier model ("code a scheduler", 2026-12-15):**
  - Kimi as `planner_deep` tagged task 2 (subprocess execution) `security`, and task 3 (the new project's CLI)
    `public_api` and `security`.
  - Rule R2-risky sends those tags to `frontier_executor` (Sonnet) with a required review: $0.17 for the two runs.
    Task 1 had no tag and ran on MiniMax for free.
  - The intake's tags have had precise definitions since ADR 0029; the planner's tags had none and were not checked.
- **Built (ADR 0045):**
  - The slim project context: on an uncached endpoint, an executor run drops the README and repo map after its
    first change (`slim_context_after_change`).
  - Nemotron 3 Ultra on NIM is marked `prompt_cache: none`.
  - The planner gets the intake's risk-tag definitions. A new-project plan drops `public_api` in code.
  - In the logic check, passing tests in a failed file count as evidence.
- **Review** (4 reviewers, each with a skeptic; 6 of 12 findings confirmed, all fixed):
  - An AGENTS.md that is a symlink was dropped by the slim context: it is now recognised by the name found.
  - The new-project rule asked the message's intake label, so a revised plan or an existing repo labelled
    new_project was wrong: it now asks the repository (made from a template, fewer than 5 source files).
  - Slimming is decided on the endpoint that answered the step, not the run's first one; the run-start rule is
    `runner.wants_slim_context`, tested against the real `models.yaml`.
  - In the logic check, a violation for one test of a file is no longer hidden by a `test_wrong` for another.
- **Checked and not built:** thinking off for `reviewer_lite` on Ultra. In a free 12-call probe, the reviews with
  thinking off rejected the correct change 2 of 3 times. Slimmer tool schemas would save about 150 tokens a call.
- **Tests:**
  - Unit: 591 passed, 19 skipped (one rate-limit timing test failed once and passed on the rerun). Ruff, format and
    mypy (102 files) clean.
  - After the review fixes: unit 594 passed, 19 skipped; ruff, format and mypy (`app`) clean.
  - Integration: logic check, agent, session flow, M7, intake and cost ladder scenarios 43 passed before the fixes;
    INTEGRATION_AFTER.
  - New: 3 loop tests, 6 unit tests in `test_agent_parts.py`, and the integration scenarios `m45_logic_partly` and
    `m45_new_project` (+ `_revise`).
- **Open (owner decisions):**
  - R2-risky still sends real security, auth, payments and migration work to Sonnet. Option: a free model executes
    and the required frontier review stays.
  - The `planner` and `planner_deep` overrides list Kimi first: the slowest planner, and the most expensive per token
    at list price.
  - `lmstudio-local` comes first for intake and small: 17 s against 2 s on Nemotron Lightning.

### 2026-12-15: A smaller prompt box (owner request; ADR 0046)
- **Owner ask:** "make the prompt taking box small".
- **Before** (measured in the app, home and session, both themes): 102 px empty on desktop, 126 px on a phone (two
  lines of blank space), and up to 366 px with a long prompt (12 lines); on a phone that hid about half the screen.
- **Built (ADR 0046, `composer.tsx`):** one line when empty on every screen; it grows to 6 lines (156 px), then
  scrolls; padding 8 -> 6 px; Send and Stop 36 px on desktop, 40 px on phones. Now 90 px empty on desktop, 94 px on a
  phone, at most 210/214 px.
- **Checked:** a test web image (`coding-agent-web:composer-test`, its own container, the live `web` left as it was)
  measured and screenshotted with Playwright: `docs/screenshots/composer-*.png` (home and session, empty and with a
  20-line prompt, 1440x900 and 390x844, light and dark). ESLint clean; vitest 131 passed (the composer test's cap is
  now 156 px). `tsc --noEmit` in the e2e container reports only `LayoutProps`, a type `next build` generates; the
  image build (which type-checks) passed.
- **Open:** the live app shows the new box after the `web` service is rebuilt.

### 2026-12-15: Vercel site 502 after Docker Desktop restarted (owner request)
- **Cause.** Docker Desktop was not running. Once it started, the stack and `ca-tunnel` came back by themselves, but
  the restarted tunnel had a new address, so Vercel answered 502 on every `/api/*` request.
- **Fixed.** Ran `scripts/vercel-tunnel.sh refresh` (production redeployed in 1 min). Checked afterwards: localhost
  3400 home, sign-in and healthz 200; Vercel home and healthz 200, and sign-in with a wrong password 401
  `invalid_credentials`, which shows the API answers through Vercel.
- **Still open:** the tunnel address changes whenever Docker or the PC restarts (see the 2026-12-14 entries).
- **2026-12-16:** down again overnight (Cloudflare deleted the quick tunnel while the PC slept). Ran `refresh` again
  (58 s); Vercel home and healthz 200, wrong-password sign-in 401.
- **2026-12-16, later:** down again; `refresh` (54 s), then `watch` started as a background task of the Claude Code
  session (it stops when that session ends).
- **Owner decision (2026-12-16): move the backend to a Linux server (ADR 0018), not Render.** Render was asked for
  first and ruled out: Render staff say on the community forum that services get no Docker socket and no privileged
  mode, and the worker needs the Docker engine for the sandboxes. Render's split option (API, Postgres and Redis on
  Render, worker on this PC) and a sandbox without Docker were offered and not chosen.
  - **Waiting on the owner:** a server (Ubuntu 24.04, at least 4 vCPU, 8 GB RAM, 60 GB disk, nothing else on it),
    SSH access from this PC, and a DNS name for `API_DOMAIN` (or VERIFY an `<ip>.sslip.io` name with Let's Encrypt).
  - Then follow `docs/deploy.md` sections 2-4. The server clones from GitHub, so commit and push the local work first
    (or copy the folder), and copy the model keys to the server's `.env` over SSH, never through git.

### 2026-12-21: A free public site on Render (ADR 0047 and ADR 0048; built and rehearsed, not deployed)
- **Owner asks:** a link on Render that anyone can use, with sign-up (12-20). On 12-21: it must work while the PC is off,
  and it must be free. Approved: once the E2B part is built and tested, push all code to a new branch `render-deploy` of
  the public repository and point the Render service `Hybrid-agent` at it. Not approved: pushing `main`, deleting
  services, spending money.
- **Built:**
  - ADR 0047: sign-up, admin-only routes, limits per visitor, own usage only, migration `0004_visitors`, `/sign-up`.
  - ADR 0048: one container with everything (`deploy/render/`, `render.yaml`, `app/serve.py`), E2B sandboxes
    (`app/sandbox/hosted.py`, `sandbox/e2b.Dockerfile`, `enter.sh`, `leave.sh`), the free Gemini models
    (`models.free.yaml`) through a client without LiteLLM (`app/llm/direct.py`), 15 messages a day per visitor, and
    Google's terms on the sign-up page.
  - Fixes that also help the local app: `rpc.call` waited at most 5 s for the worker (merge, push and big file lists
    ended in a 500); Google's "requests per minute" refusal was read as "out of credits"; when every model is busy the
    app says so instead of "add an API key".
- **Checked:**
  - Unit 646 passed; ruff, format and mypy clean (110 files). Frontend: ESLint clean, 141 Vitest tests, `next build`.
  - Integration on Docker: 157 passed. The same scenarios on `HostedManager` with a stand-in for E2B on local Docker
    (`TEST_SANDBOX=e2b`): 87 passed, 2 skipped. Two of them (stop within 2 s, approval) failed once while other heavy work ran on
    the PC, and passed when their file ran alone.
  - Rehearsal with Render's limits (512 MB, 0.1 CPU) and **real free Gemini models**, E2B played by local Docker: a bug
    fixed in 45 s (13 model calls); a tic-tac-toe game planned and built in 5 minutes (20 calls). At most 276 MB used.
    First start 44 s, a wake-up 33 s.
  - Screenshots of the new sign-up page: `docs/screenshots/sign-up-{1440,390}-{light,dark}.png`.
- **Free Gemini, measured 12-21, 16:00-16:40 UTC:** Hydrogen, Helium, 3.8 and 3.6 Flash answered 503 "high demand" to
  nearly every call and allow 20 requests a day; 3.1 Flash-Lite answered about half; 3.5 Flash-Lite nearly all, with
  bursts of refusals. One game build stopped because all of them were busy; retries and rest times were tuned after it.
- **Not checked yet, needs the owner's E2B key:** the image build at E2B, `enter.sh` and "no sudo" there, the domain rules
  (also `*.` entries), pause and resume, that no port is public, finding sandboxes by label.
- **Open:** two integration tests failed once each with `command_failed` right after the logic check, in the first
  parallel run of 12-20 only. Not reproduced since; cause unknown.
- **Render account:** `Hybrid-agent` (free, Oregon, auto-deploy from `main`). It needs
  `dockerfilePath: ./deploy/render/Dockerfile`, the branch and the environment of `render.yaml`. The API key in
  `.env.deploy` may change services but not create databases. Leave the other three services alone.
- **Neon is set up** (owner request, 2026-12-21): the owner's project (Oregon, Postgres 18, free plan) is linked in `.neon`,
  its direct address is in `.env.deploy`, `production` is still empty. No `neon.ts`: it would install npm packages here.
  - On a temporary branch, with Render's limits and the E2B stand-in: migrations, sign-up, upload, a session, live events,
    terminal and changes work. One query from this PC takes 0.9 to 1.6 s (distance), so times here say nothing about
    Render, which is in the same region. The branch is deleted.
  - Integration tests on a local Postgres 18 (hosted backend, stand-in): 87 passed, 2 skipped.
  - The Neon plugin of Claude Code (skills and MCP server) is installed for the owner's user.
- **Paused by the owner for an hour (2026-12-21, 23:40)** to look at the Vercel link of the local app
  (https://hybrid-agent-sigma.vercel.app: it works only while this PC is on).

### 2026-12-22: The public site's sandboxes at Vercel instead of E2B (ADR 0049)
- **Owner asks:** Vercel Sandbox instead of E2B ("yes vercel", 12-21), then "continue" with a Vercel token (12-22).
- **Built:** `app/sandbox/hosted.py` rewritten (one drive per visitor, throwaway sandboxes, sessions as slots),
  `hosted_usage.py` with the table `sandbox_runs` (migration `0005_sandbox_runs`) and the limits per site and visitor,
  `hosted_template.py`, `sandbox/hosted-setup.sh`, `agent-tools/{enter.sh,slot.sh,run.py}`, new settings, a notice on
  the sign-up page that unused files can be deleted. E2B's code is gone.
- **Measured on the real service** (region `pdx1`, Python library `vercel-sandbox` 1.5.0):
  - Create 1.3 to 2 s, stop 2.7 to 3.9 s. Files on a drive survive a stop, the time limit and deleting the running sandbox,
    also without `sync`. A second writer gets 409 `drive_attached`. Processes and other files are lost.
  - Commands run as root (`sudo=True`); `PATH` and `HOME` are then reset, so `enter.sh` sets them. Other variables get
    through and are not in the process list.
  - `Command.kill()` leaves the children running, so every command has a control group (`cgroup.kill`).
  - `wait()` ends only when nobody holds the output any more. A server started with `&` kept its command "running" until
    the time limit; `run.py` solves it.
  - `GET /api/v2/sandboxes/sessions` (`limit` at most 50) gives CPU time, duration and traffic per run. The figures
    disappear some time after a sandbox is deleted: stop, save the figures, then delete. While one runs they show 0, so
    `/proc/stat` is read inside.
  - One command takes 1.1 to 1.5 s from this PC, a 3 MB upload 17 s.
- **Checked on the real service** (43 checks, all passed): no way to root, to the drive or to other sessions; 6 allowed and
  7 blocked addresses; no mail port; the push token unreadable; pip, npm and git; time limit, Stop, background servers,
  live output, 3 MB in and out, a full drive, a sandbox stopped behind our back, a restart of the site, a second project,
  the limit message, and that nothing is left behind.
- **Tests:** unit 673 passed, 1 skipped (it needs root); ruff, format and mypy clean. Integration on Docker: 165 passed. The same scenarios on
  `HostedManager` with a stand-in for Vercel on local Docker (`TEST_SANDBOX=vercel`): 88 passed, 2 skipped (one new test
  failed at first because it counted a process of the stand-in; corrected and passed). Frontend: ESLint clean, 142
  Vitest tests, only the two known `LayoutProps` errors in `tsc`.
- **Rehearsal** in the Render image with Render's limits, real Vercel sandboxes and real free Gemini models: start 34 s,
  sign-up, 3 MB upload, import 36 s, a bug fixed in 165 s (45 s with local Docker on 12-21), files, terminal, changes.
  At most 258 of 512 MB. The visitor's sandbox used 2.6 s of CPU. Nothing was left at Vercel after the project was
  deleted.
- **Pushed:** the branch `render-deploy` is on GitHub (12-22). `main` is unchanged.
- **Live since 2026-12-22, 00:44 (IST): https://hybrid-agent-th4f.onrender.com** on commit `6b09848`. The owner widened the
  Render key (`services.read_write`), so the service could be pointed at the branch; environment variables still answer 403,
  so the owner pasted them from `.env.render-site` (git ignores it). Auto-deploy is off: push, then Manual Deploy.
- **Checked over the internet:** sign-up (box required, foreign `Origin` refused, limit per address), Cloudflare sends the
  country, 3 MB upload 2 to 4 s, import 19 s, live events, a bug fixed, terminal without keys, changes, another account
  sees nothing, files after a restart, admin sign-in, deleting a project, pages in a real browser at 1440 and 390.
- **Fixed after the first live session:** reviews waited two minutes for two silent bigger models (196 s, now 54 s for
  the same job); Redis is on a file instead of a port, because Render tries open ports once a minute; Vercel's library
  logged three lines per command.
- The four test accounts and their projects are deleted. All of these checks took 34 CPU seconds of the month's 4 hours.
- **For the owner:** replace the keys that were pasted in a chat (Render, Gemini, Vercel) and the local `ADMIN_PASSWORD`.
- **Ideas:** limit Neon's compute to its smallest size, so its 100 free CU-hours last longer (ask the owner). The home page
  asks for `/projects/chat` and gets a harmless 404.

### 2026-12-22: The local app did not answer "hlo"; Gemini added (owner request)
- **Cause:** NVIDIA's free service accepted calls for MiniMax M3.1 Flash, Kimi K3.1 Pro and GLM 5.3 Flash and sent nothing
  (checked with two keys), and Nemotron 3 Ultra answers 404 "Function not found". So each message waited 180 s per model
  and then failed. Nemotron 3.5 Super VL and Lightning answer in under 1 s.
- **Done:** `models.yaml` has the two free Gemini Flash-Lite models, before the free NVIDIA models in most roles. The
  owner's `GEMINI_API_KEY` is in `.env`. The order saved on the Models page now starts with Gemini, then Nemotron 3.5
  Super VL; everything the owner had there follows. API and worker run this branch's code (migrations 0004 and 0005).
- **Checked** through https://hybrid-agent-sigma.vercel.app: "hlo" answered in 8 s. Unit tests: 674 passed, 1 skipped.
- **Way back:** image `coding-agent-backend:before-gemini`. The database dump of before is only in a temporary folder.
- The local app and the public site share this key's free limit (about 15 requests a minute).

### 2026-12-22: Checks found again from the worktree; pip build failures are fixable (owner request; ADR 0050)
- **Owner asks:** the snake game a session made did not run ("why so useless"), then "make changes so every change it
  does should be correct".
- **Cause** (session `01MAEXVDAVSQ3EF9YPN7M4F98D`, project "code a scheduler", which started empty): the checks are
  detected only at import, so this project had none. The executor wrote `requirements.txt` (pygame, pytest) and tests,
  and all 3 tasks passed with "No automatic checks are configured". `pip install -r requirements.txt` never ran.
  pygame 2.6.1 has no wheel for the sandbox's Python 3.15 and cannot be built without SDL. The tests skip themselves
  when pygame is missing. All roles ran on the free Gemini Flash-Lite (the saved Models-page order).
- **Done:**
  - `sandbox/workspace.py`: `snapshot_verify()` and `worktree_verify()`. `SandboxHandle.refresh_verify()`
    (`agent/runner.py`) updates the shared `VerifyConfig` in place (`VerifyConfig.update_from`). It runs when a turn
    opens its sandbox, before every `Verifier.run` (tasks and `/test`), and in `run_tests` when no test command is
    known. Errors keep the old checks. The project's stored `verify_detected` is not changed.
  - The checks only grow during a turn (`detect.grow`): the agent's edits cannot remove or replace a check, and an
    `npm install` the checks already run does not turn into `npm ci` because of the lock file it wrote. An
    `.agent/agent.yaml` the project did not have at import adds checks, it does not replace them.
  - `fileops snapshot` reports `has_py_tests` (all files); detection adds pytest only for Python tests. Older sandboxes
    without the flag keep the old rule. The sandbox image was rebuilt.
  - `LogicChecker.runner` follows the current config, picks its language from the narrowed command first, and asks for
    a review (no assert) when earlier cases have no runner left.
  - `envcheck`: new fixable kind `package_build` (pip build failures of a dependency, with its own guided retry); the
    project's own editable build stays a code failure; a stale npm/yarn/pnpm lock file is a fixable missing dependency.
    An environment retry now also shows the check output (`orchestrator.py`).
  - `prompts/executor.md`: packages go in the dependency file (`npm install <name>` for package.json); no tests that
    skip when a package is missing. The backend's "no checks" text is `verifier.NO_CHECKS`; the frontend card keeps
    its own text.
- **Reviewed** by two rounds of independent reviewers with verifiers (8 + 4 agents). Confirmed findings were fixed: the
  npm ci switch, pytest in JS projects, checks removable by the agent's edits, the logic check's assert, the project's
  own build counted as an environment problem, the 20,000-file cap on `has_py_tests`, the yarn/pnpm hint. Rejected as
  by design: the ladder order in `progress.compare` when a stage appears mid-task (the agent's own change caused it).
- **Tests:** new `tests/unit/test_redetect_checks.py` (29 tests, with the real pygame output). Unit suite with
  `./sandbox` and `./deploy` mounted: 703 passed, 1 skipped (needs root). Integration (real sandbox, FakeModel):
  `test_session_flow`, `test_m7_scenarios`, `test_agent_scenarios`, 32 passed. ruff, format and mypy clean.
- **Running:** the sandbox image, api and worker are rebuilt with this code. On the game's worktree in `ca-sbx-m4f98d`,
  detection now gives setup `pip install -r requirements.txt` and test `pytest -q -rA --junitxml=/tmp/ca-junit.xml`
  (before: none). Local and Vercel `healthz` 200. One rebuild failed on a network timeout to ghcr.io; the retry worked.
- **For the owner:** the game's `requirements.txt` still has `pygame>=2.0.0` next to `pygame-ce>=2.5`; remove the
  pygame line. Stronger models for planner_deep and reviewer on the Models page would catch more (they cost money).

### 2026-12-22: Live tester run: a cron library from scratch (owner request)
- **Task** (live models, session `01MAF54EKRDBPKAT40EFP0TPZY`, new project): a `cronsched` package with a precise spec
  (5-field syntax, names, steps, macros, the Vixie day rule, 10-year search, CLI, ValueError rules). Done in 16 min for
  USD 0.05: 3 tasks passed. Gemini 3.5 Flash-Lite did most work; the first task escalated to Claude Sonnet 5.5 after the
  logic checker found failing cases three times. ADR 0050 worked live: setup and pytest ran on every task.
- **Tested independently:** 434 spec-only tests from three writers who never saw the code, plus a brute-force
  reference (all 434 pass on the reference). The generated code passed 422; every schedule it computed matched the
  reference in about 2000 random comparisons.
- **Defects the app did not catch:**
  - valid expressions crash with `UnboundLocalError` when a field lists a name before a stepped item (`Sun,*/3`,
    `jan,*/6`); left-over first parser in `cron.py`, with "Wait!" comments;
  - day of week `a/step` stops at 6, so `1/2` leaves out Sunday (spec: up to the field maximum, 7);
  - non-ASCII digits and line breaks between fields are accepted (spec: invalid);
  - `pytest` in a clean copy fails with "No module named cronsched": the checks passed only because the agent had run
    `pip install -e .` in the sandbox, which stays installed between checks;
  - `next_after` steps minute by minute (about 3 s for `0 0 30 2 *`); correct but slow.
- **Ideas:** run the checks so that a package the agent installed by hand cannot make them pass (or add the project
  root to the test path); stronger planner, checker and reviewer models; the agent's own tests were thin (8 tests).

### 2026-12-22: Follow-ups that the app could not finish (owner request; ADR 0051, ADR 0052)
- **Owner asks:** "send the app follow up so that it fully able to solve the user query correctly". The bug report
  from the cron tester run (above) went to the same session as a follow-up message.
- **Follow-up 1** (Gemini 3.5 Flash-Lite) was marked **passed** after 8 steps and changed no file. The model ran the
  old tests, which passed, and then only read files while it planned. The done check (ADR 0031) took the passing
  tests as "done". Fix: **ADR 0051**. A passing test run counts as done only when the worktree differs from where the
  task began, not counting files a test run leaves behind (caches, coverage reports).
- **Follow-up 2** (Gemini, then Claude Haiku 5.5, then Claude Sonnet 5.5) wrote correct code: all 676 independent
  tests passed, and so did its own 16 tests in a clean copy. Yet the task **failed**. The logic checker saw only the
  bug report, not the first spec. It assumed day of week is 1-7, wrote a test that expects `MON,*/2` to give
  {1, 3, 5, 7} (the spec says 0 and 7 both mean Sunday), confirmed the test, and re-ran it on every attempt. Sonnet
  said the test was wrong; nothing read that. Fix: **ADR 0052**:
  - the checker (contract, hunt, confirm) and the review now get the user's earlier requests in the session;
  - `finish(dispute=...)` lets the coding model object to a logic-check test. The checker looks again once per case
    and run. It remembers why it kept a case, and then only `test_wrong` sets that case aside;
  - a case set aside forces a review, for the rest of the task, from another model family when one is set up;
  - an escalation handoff carries the checker's feedback, with the hint on how to object;
  - a test that rests only on an assumption is `unclear`, not a violation.
- **Reviewed** by two rounds of independent reviewers with adversarial verifiers (6 + 4 agents). Fixed from round 1:
  - the done check took an earlier failed task's leftovers as this task's change (now a per-task baseline);
  - the artifact filter missed `coverage.json`/lcov/tox and treated any `coverage/` source folder as an artifact;
  - the forced review could run on the objector's own family (hybrid `reviewer` was Claude only; GPT-5.5 and Kimi
    are now its last fallbacks, and a same-family review is named in the summary);
  - a later "skipped" logic check lost the forced review;
  - the handoff cut off the end of the feedback;
  - hearing was per run, not per case;
  - a rejected objection got a fresh look with no memory.
  Fixed from round 2: the next run was told "already heard in this run", and a case the answer did not judge was
  stored as kept. Rejected as by design: `unclear` does not set aside a case kept before.
- **Tests:** new `tests/unit/test_logic_followups.py`, a new scripted scenario
  `test_an_objection_to_a_wrong_test_is_heard` (`m52_logic_dispute.yaml`), and new done-check tests in
  `test_executor_loop.py`. Unit suite 730 passed, 1 skipped. Integration: logic scenarios, session_flow, m7, agent,
  intake and cost ladder, 44 passed. ruff, format and mypy clean.
- **Live re-test** (new code in api and worker; the worktree reset to the unfixed checkpoint `0d49475`; the same bug
  report sent again): one task, routed by rule R2 (risky: public_api) to Claude Sonnet 5.5, **passed on its first
  attempt in about 2 minutes for USD 0.117**. Setup, the project's 25 tests, the logic check (Gemini 3.5 Flash-Lite as
  checker_deep; it wrote one Hypothesis test, for R6) and the required review passed. Checkpoint `aa17ccf`.
  - **Tested independently:** all 676 independent tests passed in 10 s, the project's own 25 tests passed in a clean
    copy after only `pip install -r requirements.txt`, and no "Wait!" leftovers.
  - The objection path did not come up live: this time the checker wrote no wrong test (its contract took R2 from the
    bug report, "up to the field maximum of 7"). That path is covered by the scripted scenario.
  - Session cost now USD 0.2388 (USD 0.1221 before). Approval `01MAF9G0S9T94TR5KGQ5DBD5NM` (the failed follow-up 2)
    was answered "stop", with no model call.
- **Note for the owner:** the saved Models-page routing lists open models first for `reviewer`, so the review after
  a Claude objection goes to Gemini 3.5 Flash-Lite, a weak reviewer. A stronger open reviewer first in that list (or
  Sonnet) would make this safeguard stronger.

### 2026-12-23: Vercel tunnel; Render site tested; Claude on the public site (owner request; ADR 0054)
- **Vercel link down.** The local app answered 200. The Cloudflare quick tunnel dropped every few minutes over QUIC, so
  `scripts/vercel-tunnel.sh refresh` now starts `cloudflared` with `--protocol http2` and recreates its container
  (`cde339b`). The tunnel then stayed up, but Cloudflare's DNS answered NXDOMAIN for every new `trycloudflare.com`
  name, so Vercel still got 502. That is on Cloudflare's side; a named tunnel (own domain) would avoid it.
- **Render site tested** (https://hybrid-agent-th4f.onrender.com, commit `6b09848`): 37 s to wake; every page loads;
  admin sign-in; a build request ("leap year") planned 2 tasks, both passed in 3 minutes, `leap.py` correct; files,
  changes, terminal (`pytest` 3 passed, `pip install` works) and Ask mode work; USD 0.00 (20 Gemini calls). Test
  project deleted. Findings: no Claude (by design, ADR 0048); 7 commits behind; Render's firewall answers 403 "Blocked"
  to some terminal commands (`python -c "..."` with `2>&1`) before the app sees them.
- **Pushed** `render-deploy` (owner approved): `c3e476f..cde339b`. The owner presses Manual Deploy on Render.
- **Claude on the public site** (owner approved, with hard spending limits): **ADR 0054**.
  - New endpoint client `anthropic` (`app/llm/claude.py`): the official `anthropic` SDK 2.25.0 (new dependency, with
    `docstring-parser`), streamed, prompt caching kept. History converted from the OpenAI format and back; thinking
    blocks round-trip; refusals, cut-off tool calls and server-side fallbacks handled; errors mapped to `DirectError`.
    The SDK (about +70 MB) is loaded in a thread at worker start only when a Claude endpoint has its key.
  - `models.free.yaml`: Sonnet 5.5 first for the frontier roles, Haiku 5.5 for the cheap executor, Gemini after them in
    every list (so nothing changes without `ANTHROPIC_API_KEY`); "Open only" lists only free models.
  - **Budgets, two layers:**
    - `check_budgets` (before a run and between steps): a used-up budget no longer stops a call that is free. A
      run's step is checked by its own model, anything else by the session's policy. The message tells the visitor
      to choose "Open only".
    - `DbSpendGuard` (`app/llm/budget.py`, set at worker start and in the evals CLI): the model client asks it before
      every paid attempt, retries included. It refuses with `budget_reached` when the run's task, session, user or
      month budget is used up. A paid Claude call that breaks off after billing started (Stop, timeout, lost
      connection) is written to `llm_calls` with status `aborted`, priced at the model that answered. If the session
      was deleted meanwhile, the row keeps the owner and project, without run and session links.
  - **Also:** the order of interleaved thinking, text and tool blocks is kept for replay (`block_order`, stripped
    before any other provider). A refused reply ends a streamed half answer with a short note. A `max_tokens` cut
    breaks only the last block. A spend-limit 429 (`enforced_spend_limit_reached`) counts as quota, not rate limit.
    `/api/v1/status` has `claude_models`; when it is true the sign-up notice names Anthropic too (screenshots
    `docs/screenshots/sign-up-claude-{1440,390}-{light,dark}.png`).
  - `render.yaml`: `ANTHROPIC_API_KEY` (set by hand), `USER_MONTHLY_BUDGET_USD=0.50`, `MONTHLY_BUDGET_USD=10`.
    `docs/deploy.md` section 5. The two budget values are also at the end of the local `.env.render-site`
    (gitignored), because the Render service was made by hand and does not read `render.yaml`.
  - **Live check** (about USD 0.015, local key): Haiku and Sonnet made a tool call and answered after its result; the
    second call read 3,323 cached tokens; Sonnet took its own signed thinking block back; effort and fallback settings
    accepted.
  - **Two adversarial reviews** (workflows of 8 and 4 agents):
    - Round 1: 13 confirmed findings, all fixed. Among them: one-shot and compaction calls could pass a used-up
      budget; broken-off spend was not recorded; fallback replies were priced at the wrong model; the spend limit
      was read as a rate limit; block order was lost; a refused reply left a half answer; the SDK was imported on
      the event loop; a stream without its end looked whole.
    - Round 2 (on the fixes): 10 confirmed, 9 fixed. The payer was lost when a session was deleted; the guard was
      asked once per model instead of per attempt; broken-off calls were priced at the requested model; a compaction
      budget stop sent no error event; the evals CLI had no guard; the cut-off rule broke a whole call; a half answer
      stayed on screen; docs said spend limits are per key (they are per Console workspace). Kept on purpose: after
      a server-side fallback all attempts are priced at the answering model, which can only overstate the cost.
  - **Tests:** new `tests/unit/test_claude_client.py`, plus registry, executor-loop and visitor-budget tests. Unit 769
    passed, 1 skipped (with `/sandbox` and `/deploy` mounted). Integration (visitors, LLM layer, agent and M7
    scenarios, app settings, spend outlives sessions): 54 passed. Two M7 scenarios failed once in the long combined
    run and passed alone and in a full run of their file (timing). Frontend: vitest 150 passed, ESLint and tsc clean.
    ruff, format, mypy (113 files) clean. Images rebuilt; local api and worker restarted; healthz 200.
  - Pushed to `render-deploy` with this entry (owner approved).
- **Still open:** an "Auto" session does not move to free models by itself when a paid budget is used up (needs the
  orchestrator and session turn to choose with the budget in mind). The sandbox template on Vercel can be rebuilt for
  ADR 0050's `has_py_tests` (optional; command in `docs/deploy.md`).
- **Owner to do on Render:**
  - In the Anthropic Console, make a workspace for the site alone, set its monthly spend limit, and create the key in
    it. Spend limits are per workspace, not per key.
  - On Render set `ANTHROPIC_API_KEY`, `USER_MONTHLY_BUDGET_USD=0.50` and `MONTHLY_BUDGET_USD=10`, then Manual
    Deploy.

### 2026-12-23: The agent asks when a request is unclear (owner request; ADR 0053)
- **Owner ask:** "enable human clarification" instead of guessing what a vague request ("make the app faster") means.
- **Before:**
  - nobody asked: the coding model decided alone, and the logic checker's assumptions showed only after the work
    was paid for;
  - the `ask_user` tool (plan 5.6) was built but never offered to a run;
  - the UI held every message back while the session was `waiting_approval`.
- **Built (ADR 0053):**
  - **Intake:** new fields `clarity` (clear / assumed / unclear) and `questions` (at most 3) in `IntakeTriage`,
    `IntakeAnalysis` and `IntakeResult`. The analysis, which read the code, wins. Prompts `intake.md` and
    `intake_analyst.md` say when a request is unclear.
  - **Rules in code** (`agent/clarify.py`, `questions_to_ask`). The agent asks before any work only when all hold:
    the session is not hands-off (auto-approve plans off), the request is not already an answer, the mode is build
    or plan, the intake says unclear and asks something, and the task is not small (ADR 0028). Otherwise it goes
    ahead as before.
  - **Before the work:** the turn stores an approval of kind `clarify` and ends `waiting_approval` ("The agent has a
    question about your request"). No planner or executor runs. The next build or plan message is the answer: the
    turn joins request, questions and answer into one request, saves it on the message (`content.request`, so
    Resume runs the same) and never asks twice. Stop withdraws the question. `POST /approvals/{id}` refuses a
    `clarify` (409 `answer_with_message`).
  - **During the work:** executor runs get `ask_user` when someone can answer; one question per task (the second
    gets "decide yourself"). It waits for an approval of kind `question`; `POST /approvals/{id}` takes `answer`
    (allow needs one, 400 `empty_answer`; deny = "let the agent decide"). The answer joins the turn's request, so
    the logic check and the review see it.
  - **Task time limit:** the 30 minutes (ADR 0012) leave out time spent waiting for the user, for command approvals
    too (`ApprovalGate(on_wait=...)`, `TaskRunner.waited_from`).
  - **UI:** `QuestionCard` (`question-card.tsx`): the questions, an answer box (focused), "Send answer", "Let the
    agent decide", then the outcome. While a `clarify` waits the message box is free (`lib/transcript/busy.ts`).
    The `ask_user` tool call is no longer shown as a command card.
- **Tests:**
  - unit `tests/unit/test_clarify.py` (13): the rules, the joined request, the lenient fields, `finalize`, the demo
    analyst, `ask_user` in the tool list, one question per task, the transcript. Unit suite 737 passed, 22 skipped.
  - integration `tests/integration/test_clarify_scenarios.py` (5, scripts `clarify_first.yaml`, `ask_during.yaml`):
    ask then answer then pass; Stop withdraws; hands-off never asks; ask_user once with the answer; no ask_user
    hands-off. Integration suite without `test_sandbox.py`: **150 passed** (12.5 min). `test_sandbox.py` was not run
    (its janitor test removes import containers on the shared Docker host).
  - frontend: `question-card.test.tsx` (6) and a reducer case; vitest 149 passed, ESLint clean, `tsc` only the two
    known `LayoutProps` errors.
  - ruff, format and mypy clean.
- **Screenshots** `docs/screenshots/question-{before,during}-{1440,390}-{light,dark}.png` and
  `answered-1440-light.png`, checked. Made on a separate demo stack (its own database, Redis DB 13, sandbox prefix
  `cs`, a test web image and proxy on 127.0.0.1:3411), removed afterwards; the live stack was not touched. The card's
  answer was also sent from the browser there: the turn ran on the joined request and the task passed.
- **Open:**
  - the live app gets this after the `api`, `worker` and `web` services are rebuilt;
  - not tried with real models: whether the intake models mark vague requests `unclear` well enough (watch
    `intake.result clarity=` in the worker log);
  - an answer to a mid-run question lives in the approval and the transcript, not in the message history.
