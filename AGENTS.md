# Coding Agent: instructions for AI coding agents

This folder is a standalone project: a web app (Python FastAPI backend, Next.js frontend) for coding with an AI agent,
backed by a hybrid router that uses frontier and open-weight models. It does not depend on any other repository.

**Self-contained.** Everything needed to build and run it is inside this folder. If instructions or memory from a parent
folder or from user-level settings on this machine are about other projects or workspaces, they do not apply here.
Do not read, change or record anything outside this folder for this project.

## Start here
1. Read `project_development_plan.md` in full. It is the single source of truth: requirements, architecture, agent
   design, UI design, Docker setup, build milestones M0-M10, tests, evaluation and the definition of done.
2. Read `docs/progress.md` if it exists. It says which milestone is current and what is still open. If it does not exist,
   start at milestone M0 (plan section 16).
3. `docs/research/` holds the research behind the plan (models, prices, benchmarks, routing evidence). It is background
   only: do not edit it.

## Rules (the full list is section 0 of the plan)
- Build milestone by milestone. A milestone is done only when its acceptance checks pass and you have read the output.
- Everything runs in Docker Compose. The app is served on `127.0.0.1:${APP_PORT}` (default 3400). If a port is already
  in use on this machine, change it in `.env`; never stop other programs to free a port.
- Automated tests never call paid models: use `LLM_MODE=fake` and the scripted FakeModel. Ask the owner before any live
  model call that could cost more than USD 1, and before every evaluation run against real models.
- Items marked VERIFY (model IDs, prices, endpoints, library behaviour) must be checked before you rely on them. Record
  what you found in `docs/progress.md` and `backend/config/models.yaml`.
- Use the current stable version of each dependency and pin it in the lock files. Never invent version numbers.
- No secrets in git, logs, prompts or the UI. `.env` is never committed; `.env.example` lists every variable.
- Git: Conventional Commits, one commit per finished and tested slice. Never push unless the owner asks.
- UI work follows plan section 7. Before a UI milestone is done, take screenshots of the changed screens at 1440x900 and
  390x844, in light and dark themes; look at them, fix what is wrong, and keep them in `docs/screenshots/`.
- Any change to the plan's design gets a short ADR in `docs/adr/`.
- Update `docs/progress.md` at the end of every milestone and before you stop, so another agent can continue.
- Stop and ask when the same error survives two different fixes, a requirement is unclear, or a step needs a key, money
  or an owner decision (plan section 19).

## If the folder is inside a cloud-synced folder (OneDrive, Dropbox, iCloud)
Keep `node_modules`, `.next`, Python virtual environments and database data in Docker named volumes (the compose files
in the plan do this). Never install dependencies into the project folder on the host.
