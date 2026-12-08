# Coding Agent

A self-hostable web app for coding with an AI agent, in the style of Claude Code on the web. A cost-aware router sends
planning, review and hard problems to frontier models (Claude, GPT) and routine coding to open-weight models
(DeepSeek, MiniMax, GLM through NVIDIA NIM or paid hosts). Every change is verified by build, lint, type and test checks
before it counts.

**Status:** being built milestone by milestone. See [docs/progress.md](docs/progress.md) for what works today and
[project_development_plan.md](project_development_plan.md) for the full plan.

## Run it
You need Docker (Docker Desktop on Windows or macOS, Docker Engine with Compose v2 on Linux) and Git. About 8 GB of
free RAM and 10 GB of free disk for Docker are recommended.

Windows (PowerShell):
```powershell
.\scripts\dev.ps1 init        # creates .env and generates APP_SECRET_KEY, POSTGRES_PASSWORD, ADMIN_PASSWORD
# Edit .env: add a model key (for example NVIDIA_API_KEY), or set LLM_MODE=fake for demo mode without keys.
.\scripts\dev.ps1 sandbox     # builds the sandbox image once
.\scripts\dev.ps1 up          # builds and starts everything
```

macOS / Linux:
```bash
scripts/dev.sh init && scripts/dev.sh sandbox && scripts/dev.sh up
```

Then open http://localhost:3400 and sign in with `ADMIN_EMAIL` / `ADMIN_PASSWORD` from `.env`.
If port 3400 is taken, change `APP_PORT` in `.env`.

## Everyday commands
| Purpose | Windows | macOS / Linux |
| --- | --- | --- |
| Start / stop | `.\scripts\dev.ps1 up` / `down` | `make up` / `make down` |
| Hot reload (dev) | `.\scripts\dev.ps1 dev` | `make dev` |
| Backend tests | `.\scripts\dev.ps1 test` | `make test` |
| Lint and types (both apps) | `.\scripts\dev.ps1 lint` | `make lint` |
| End-to-end tests (demo mode) | `.\scripts\dev.ps1 e2e` | `make e2e` |
| Health check | `.\scripts\dev.ps1 smoke` | `make smoke` |
| Logs | `.\scripts\dev.ps1 logs` | `make logs` |

## Build it with an AI agent
Open this folder in Claude Code (or another coding agent) and say:

> Read project_development_plan.md and build the project milestone by milestone. Keep docs/progress.md up to date.

The agent's rules are in [AGENTS.md](AGENTS.md) and [CLAUDE.md](CLAUDE.md).

## Folders
| Path | What |
| --- | --- |
| `project_development_plan.md` | Requirements, architecture, UI design, milestones, tests, evaluation |
| `backend/` | FastAPI API, worker, agent, router, model layer (Python) |
| `frontend/` | Next.js web app |
| `sandbox/` | Image for the per-session sandbox containers, plus the file tools that run inside them |
| `proxy/` | Caddy config: one origin for the app and the API |
| `docs/progress.md` | Build log: current milestone, checks run, versions, open questions |
| `docs/adr/` | Decisions that differ from the plan |
| `docs/research/` | Research behind the design (7 Dec 2026) |
