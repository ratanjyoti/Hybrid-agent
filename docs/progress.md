# Build progress

Source of truth: `project_development_plan.md`. This log says where the build stands so any agent can continue.

## Current state (2026-12-09)
- **M0 to M8 done** (acceptance checks passed, see log). **Current milestone: M9 Evaluation harness v1.**
- The stack runs **live** (`LLM_MODE=live` in `.env`, owner's choice 2026-12-09) with the owner's NVIDIA key. The
  NIM smoke tests passed. OpenAI's key has no credits, and there is no Anthropic key, so the frontier roles fall
  back to open models with a warning (see open questions).
- Browser tests switch the api and worker to demo mode and back again: use `scripts/dev.sh e2e [args]`.
- Docker Desktop's engine crashed during the first `docker compose build` (drive C: had ~3.5 GB free; Docker's data
  disk lived on C:). **Resolved 2026-12-08: Docker's data disk now lives on E:** (owner's choice), see below.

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
- [ ] M9 Evaluation harness v1
- [ ] M10 Hardening and docs

## Open questions for the owner
- For real hybrid routing, frontier models need a working key: add `ANTHROPIC_API_KEY`, or add credits to the
  OpenAI account (it returns `insufficient_quota`). Until then the planner, reviewer and frontier executor use
  open models on NIM. The Models page shows each model's status.
- The NVIDIA key was pasted into the chat on 2026-12-09. Rotating it at build.nvidia.com is recommended.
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
| Backend libs | fastapi 0.165.2, uvicorn 0.56.0, sqlalchemy 2.1.10, asyncpg 0.32.0, alembic 1.20.1, pydantic 2.14.4, pydantic-settings 2.16.4, litellm 1.112.2, docker 7.2.0, redis 8.2.0, structlog 26.1.0, argon2-cffi 25.1.0, pyjwt 2.15.1 |
| Backend dev | pytest 9.2.0, pytest-asyncio 1.5.0, pytest-cov 7.1.0, respx 0.23.1, ruff 0.17.6, mypy 2.4.1 |
| Frontend | next 16.5.1, react 19.3.1, tailwindcss 4.3.3, shadcn 4.24.1 (Radix base, Nova preset), TanStack Query 5.108.6, zustand 5.1.0, Monaco react 4.7.0, xterm 6.0.0, recharts 3.11.3, vitest 5.1.2, Playwright 1.65.2, @axe-core/playwright 4.14.1 |
| TypeScript | 5.9.3, as chosen by create-next-app 16.5.1. TypeScript 7.0.2 is the newest release, but the generated ESLint/Next toolchain pins `^5`; kept for compatibility. |
| @types/node | raised from the scaffold's `^20` to `^26` (matches the Node 26 runtime; vitest 5 needs >= 22) |

## Notes for the next agent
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
