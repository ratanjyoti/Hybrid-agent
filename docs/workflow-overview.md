# How the hybrid coding agent works

**In one line:** a cheap model works first, the project's real tests decide whether the work is right, and a strong
model steps in only for the task that gets stuck.

The agent splits a request into small tasks and gives each task to a cheap open model. The project's own build, lint
and tests judge the result. A task moves to an expensive frontier model only when the checks show it is stuck, and the
next task starts cheap again.

| | |
|---|---|
| **3 price levels** | tiny, open, frontier (plus rescue) |
| **6 checks** | setup, build, lint, typecheck, test, acceptance |
| **2 steps up** | open → frontier → stop and ask the user |

---

## 1. The whole flow for one task

```mermaid
flowchart LR
    R[Request<br/>user's chat message] --> U[Understand<br/>tiny model labels it]
    U --> P[Plan<br/>split into tasks]
    P --> M[Pick model<br/>rules R1 to R9]
    M --> W[Work<br/>open model in the sandbox]
    W --> C[Check<br/>build, lint, tests]
    C -- pass --> S[Save<br/>git commit]
    S -- next task starts cheap again --> M
    C -- fail --> D{Decide}
    D -- getting better: retry, same model --> W
    D -- unclear --> J[Judge<br/>tiny model]
    J --> D
    D -- stuck --> F[Strong model<br/>frontier, with history]
    F -- passes --> S
    F -- fails too --> X[Stop<br/>ask user: rescue?]
    D -- broken environment<br/>or hard limit hit --> X

    style D fill:#ffe600,stroke:#111,color:#111
    style F fill:#111,color:#fff
```

The same flow in plain text:

```
Request → Understand → Plan → Pick model → Work → Check ──pass──→ Save → (next task, cheap again)
                                             ↑        │
                                             │       fail
                                             │        ↓
                              retry (better) └──── DECIDE ──unclear──→ Judge (tiny model)
                                                      │
                                    ┌──── stuck ──────┼──── broken environment / limit hit ────┐
                                    ↓                                                          ↓
                         Strong model (frontier) ──fails too──────────────────────────────→  Stop: ask the user
                                    │                                                     (retry with rescue model?)
                                  passes → Save
```

---

## 2. The backend: six containers, and the worker does the agent work

Everything runs in Docker Compose. The browser never waits on a model: it sends the message, then listens to a live
stream of events while a background worker does the work.

```mermaid
flowchart TB
    B[Browser<br/>Next.js web app] -- message --> A[api<br/>FastAPI]
    A -- job row --> DB[(Postgres<br/>jobs, sessions, events, costs)]
    WK[worker<br/>orchestrator] -- claims job<br/>SKIP LOCKED --> DB
    WK -- publish events --> RD[(Redis)]
    RD -- live events --> A
    A -- SSE stream --> B
    WK -- tools and checks --> SB[Sandbox container<br/>one per session]
    WK -- model calls --> GW[Model gateway<br/>LiteLLM + registry]
    GW --> NIM[NVIDIA NIM]
    GW --> OL[Ollama local]
    GW --> AN[Anthropic]
    GW --> OA[OpenAI]
```

| Layer | What it does |
|---|---|
| **Browser** (Next.js) | Chat, plan approval, workspace panel (files, diff, terminal), usage and cost pages. Opens an SSE stream to watch the session live. |
| **api** (FastAPI) | Saves the user's turn, adds a job row to the queue, streams events: replays them from the table, then follows Redis. |
| **Postgres + Redis** | Jobs table (claimed with `SKIP LOCKED`, heartbeat, janitor for stuck jobs). Sessions, tasks, runs, verifications, escalations, costs. Every event is stored with a sequence number and published on Redis. |
| **worker** | Runs the whole flow: understand, plan, route, executor loop, verifier, decide. Writes each step as an event. |
| **Sandbox** | One container per session; the project's files in a git worktree. The model's tools and all checks run here, never on the host. |
| **Model gateway** | One client for every provider. Tracks health, retries, parks a model that is down or out of credits, records tokens and cost. |

---

## 3. Step by step: what happens and where it lives

### Step 1. Understand: a tiny model labels the request
Before any real work, a very cheap model answers one question as JSON: what kind of job is this, how big, how hard,
how risky?

- **Backend:** intake role (`small` models: GLM Flash, Haiku, Nemotron, local Ollama).
- **Output:** `type`, `needs_plan`, `risk_tags`, `est_files`, `hard`, `summary`.

### Step 2. Plan: a big request becomes small, testable tasks
For a feature, refactor or new project, the planner writes tasks, each with acceptance checks written before any code
exists. The user approves the plan. A small bug fix skips this and becomes one task.

- **Backend:** planner role (frontier first, open models as fallback).
- **What the planner sees:** a repo map that lists the files matching the request first, plus up to 4 of those files.
  It reads more only in batches, its older reads are hidden, and near its budget it is told to write the plan with what
  it has (ADR 0014).
- Events `plan.proposed` and `plan.decided`. Each task has its own row, status, model and cost.

### Step 3. Pick a model: rules, first match wins
Each task is routed on its own. Normal work goes to the cheap open model. Risky or hard work starts on the frontier
model straight away.

Backend: `config/routing.yaml`, read by `app/router/engine.py`.

| Rule | When | Role |
|---|---|---|
| R1-plan | feature / refactor / new project that needs a plan | planner |
| R2-risky | auth, crypto, payments, migration, concurrency, public API, security | frontier executor + required review |
| R3-utility | docs, commit message, summary, title | tiny model |
| R4-devops-hard | hard devops task | devops executor |
| R5-hard | hard, more than 8 files, or cross-module | frontier executor |
| R6-ask | the user asked a question | ask |
| R9-default | everything else | open executor (40 steps, 2 checks, USD 0.15) |

The rule picks a **role**; `config/models.yaml` lists that role's models in order, and the first healthy one is used.

### Step 4. Work: the model edits code while watchers look for trouble
The model reads files, edits them and runs commands, one step at a time. Trouble is caught during the work, not only
at the end.

| Watcher | Fires when |
|---|---|
| E4 | the same action 3 times, or no progress in 8 steps |
| E5 | step or cost budget used up |
| E6 | context too large, even after compaction (at 70%) |
| E7 | model unreachable or its tool calls unreadable → switch once to the next model of the same role |

### Step 5. Check: the project's own tests decide, not the model
When the model says "done", nobody takes its word. A ladder of real checks runs in the sandbox and stops at the first
failure.

- **Backend:** `app/agent/verifier.py`: setup → build → lint → typecheck → test → acceptance.
- **Review:** a strong-model review also runs on risky tasks, on 10% of tasks at random, and on diffs over 400 lines.
- **Pass:** git commit, then the next task.

### Step 6. Decide: is the work improving or stuck?
After a failed check, the backend compares this attempt with the earlier ones and applies these rules **in order**:

1. **Hard limits:** 8 failed checks or 30 minutes per task. At the limit: stop if already on the strong model,
   otherwise escalate.
2. **Broken environment** (network, disk, missing tool): stop; a missing package gets one guided retry.
3. **Regression** (tests that passed now fail) → escalate.
4. **Exactly the same error again** → escalate.
5. **The same kind of error in the same file 3 times** without progress → escalate.
6. **Progress** (fewer failures, or a later stage) → retry, with up to 2 extra tries.
7. **Stalled** (no code change, or an error at least 85% similar) → escalate.
8. **Unclear** → ask the judge.

Backend:
- `app/agent/progress.py` turns each failure into an attempt (stage, failing and passing tests, diff) and compares it
  with the earlier ones.
- `app/agent/envcheck.py` spots environment problems.
- `escalation.assess` applies the rules.
- **The judge** (local Ollama first, at most 2 calls per task) answers continue, fix environment, escalate or stop,
  with a confidence score. The rules overrule it when its confidence is below 0.5.
- Event: `task.assessment`. Decision record: `docs/adr/0012-progress-based-escalation.md`.

### Step 7. Escalate: the strong model gets the story, not a blank page
Only the stuck task moves up. The frontier model receives a handoff written by code: what the task is, what changed,
the last check output, and one line per earlier failed attempt.

- **Backend:** `app/agent/handoff.py` builds the handoff.
- **Records:** the new run stores it as `handoff_in`, plus an `escalation` row (trigger, from model, to model).
- **Frontier budget:** 60 steps, 2 checks, USD 1.50.

### Step 8. Stop: if the strong model fails too, a person decides
There are only two steps up, so a cheap task can never turn into endless expensive spending. The user can stop, or
retry once with the rescue model.

- **Backend:** a `task_failed` approval with the options retry or stop.
- **Rescue role:** the strongest model (Claude Fable 5.2), which gets the full handoff.

### Step 9. Finish: a summary with the cost and the model mix
When every task has passed, the session ends with the changed files, test results, total cost and which models did the
work.

- **Backend:** event `session.summary`.
- **Costs:** every model call is recorded with tokens and cost, so the usage page can compare the real cost with an
  all-frontier estimate.

---

## 4. Escalation triggers at a glance

| Trigger | What happened | What the system does |
|---|---|---|
| E1 | the checks failed for the first time | reflect: same model, with the error |
| E2 | the checks failed again: same, similar or worse | escalate to the frontier executor |
| E3 | the task conflicts with the plan | replan (once) |
| E4 | going in circles | escalate |
| E5 | step or cost budget used up | escalate |
| E6 | context too large | escalate |
| E7 | model unreachable / unreadable tool calls | switch to the next model of the role (once), then escalate |
| E8 | review found blocking issues | escalate |
| ENV | broken environment | one guided retry for a missing package, otherwise stop |

If the run that fails is already on the frontier, devops or rescue role, the task **stops** instead of escalating.

---

## 5. Three price levels, each with backups (hybrid profile)

A role names a job; each role has an ordered list of models. A model that fails is skipped for 5 minutes; one that is
out of credits, for 60 minutes.

| Level | Jobs | Models, in order |
|---|---|---|
| Tiny | understand, titles, summaries, judge | GLM 5.3 Flash, Claude Haiku 5.5, Nemotron 3.5 Lightning, local Ollama (judge: Ollama first) |
| Open | most coding (open executor) | DeepSeek V4.1 Flash, MiniMax M3, GLM 5.3, MiniMax M3.1 Flash, Kimi K3.1 Pro |
| Frontier | plan, review, hard and stuck tasks | Claude Opus 5.5 / Sonnet 5.5, GPT-5.5 |
| Rescue | last try, only if the user asks | Claude Fable 5.2 |

> Current state (2026-12-10): there is no Anthropic key and the OpenAI account has no credits, so the frontier roles
> fall back to the best open model with a warning.

---

## 6. How this differs from typical model routers

| | Typical router (e.g. claude-code-router) | This project |
|---|---|---|
| When the model is chosen | once, before the work | before the work and after every check |
| How the result is judged | the answer is trusted | real tests in a sandbox |
| If the cheap model is wrong | the user finds out later | a failed check moves the task up |
| Cost control | pick cheap and hope | strong model only for stuck tasks, hard limits |

---

**Sources in the repository:** `backend/config/routing.yaml`, `backend/config/models.yaml`,
`backend/app/router/engine.py`, `backend/app/agent/orchestrator.py`, `verifier.py`, `escalation.py`, `progress.py`,
`envcheck.py`, `handoff.py`. Design decisions: `docs/adr/0007`, `0011`, `0012`. All limits are the current starting
values and will be tuned by the evaluation harness (M9).
