# How the full backend works, step by step

This file follows one user message through the whole backend, from the click on "Send" to the saved git commit. It
describes the code as it is on 22 December 2026.

**The idea in one line:** a cheap AI model does the work first, the project's own tests decide if the work is right, and
an expensive model is called only when the cheap one is stuck.

**One example is used in the whole file.** The user opens a Python project and writes:

> Add a `?q=` search filter to the `/items` list.

## Contents

1. [Words you need first](#1-words-you-need-first)
2. [The big picture](#2-the-big-picture)
3. [What happens when the backend starts](#3-what-happens-when-the-backend-starts)
4. [Sign-in](#4-sign-in)
5. [Creating a project](#5-creating-a-project)
6. [The user sends a message (API)](#6-the-user-sends-a-message-api)
7. [The worker takes the job](#7-the-worker-takes-the-job)
8. [The turn starts](#8-the-turn-starts)
9. [Intake: what does the user want?](#9-intake-what-does-the-user-want)
10. [Plan: split big work into tasks](#10-plan-split-big-work-into-tasks)
11. [Route: which model does the task?](#11-route-which-model-does-the-task)
12. [The agent loop: the model does the work](#12-the-agent-loop-the-model-does-the-work)
13. [Tools and the sandbox](#13-tools-and-the-sandbox)
14. [Checks: is the work right?](#14-checks-is-the-work-right)
15. [When a check fails: retry or move up](#15-when-a-check-fails-retry-or-move-up)
16. [The turn ends](#16-the-turn-ends)
17. [How the browser sees everything live](#17-how-the-browser-sees-everything-live)
18. [Stop, resume, approve, retry](#18-stop-resume-approve-retry)
19. [The files, changes and terminal panel](#19-the-files-changes-and-terminal-panel)
20. [One model call, in detail](#20-one-model-call-in-detail)
21. [Money: cost and budgets](#21-money-cost-and-budgets)
22. [The database tables](#22-the-database-tables)
23. [Safety](#23-safety)
24. [What happens when something breaks](#24-what-happens-when-something-breaks)
25. [Evaluations: proving that it works](#25-evaluations-proving-that-it-works)
26. [The second setup: the public site](#26-the-second-setup-the-public-site)
27. [The whole example in one table](#27-the-whole-example-in-one-table)
28. [Folder map](#28-folder-map)
29. [For the interview](#29-for-the-interview)

---

## 1. Words you need first

| Word | Meaning |
|---|---|
| **API** | The web server (FastAPI). It answers the browser fast and does no slow work. |
| **Worker** | A second Python process. It does the slow work: runs the agent, the tests, git. |
| **Job** | One piece of work for the worker. It is a row in the `jobs` table. |
| **Session** | One chat about one project. |
| **Turn** | One user message and everything the agent does to answer it. |
| **Task** | One piece of coding work. A small request is one task. A plan has many. |
| **Run** | One model working on one task. If a second model takes over, that is a second run. |
| **Step** | One model call inside a run, plus the tools that it asked for. |
| **Sandbox** | A locked Docker container where the agent's commands run. |
| **Worktree** | A separate git folder for one session, so two sessions never mix their files. |
| **Open model** | A cheap open-weight model (DeepSeek, MiniMax, GLM, ...). |
| **Frontier model** | A strong, expensive model (Claude Sonnet, Claude Opus, GPT-5.5). |
| **Role** | The kind of work a model is called for, such as `planner` or `reviewer`. Each role has a list of models. |

---

## 2. The big picture

```mermaid
flowchart LR
    B[Browser] --> P[Proxy<br/>Caddy]
    P -->|other pages| W[Web<br/>Next.js]
    P -->|/api| A[API<br/>FastAPI]
    A --> D[(Postgres)]
    A --> R[(Redis)]
    K[Worker] --> D
    K --> R
    K --> S[Sandbox<br/>one per session]
    K --> M[AI model<br/>providers]
```

Everything runs with Docker Compose ([docker-compose.yml](../docker-compose.yml)):

| Container | What it does |
|---|---|
| **proxy** (Caddy) | The only open door, on port 3400. Sends `/api/*` to the API and the rest to the web app. |
| **web** (Next.js) | The user interface. |
| **api** (FastAPI) | Checks the user, saves data, puts jobs in the queue, streams events to the browser. |
| **worker** | Same Python image as the API, different start command. Runs the agent. |
| **db** (Postgres) | Keeps everything that must not be lost, and also the job queue. |
| **redis** | Fast short messages: live events, stop signals, rate limits. It saves nothing to disk. |
| **sandbox** | Started by the worker, one per session. The user's code runs here. |

**Why are the API and the worker separate?** An agent turn can take many minutes. The API must answer in milliseconds.
So the API only writes a job, and the worker does it. Also, only the worker can control Docker. If somebody breaks into
the API, they still have no direct control of Docker.

**Why Postgres and Redis?** Postgres is the truth. Redis is only for speed. If Redis loses its data, no saved work is
lost, because every event is also in Postgres.

---

## 3. What happens when the backend starts

**The API** ([main.py](../backend/app/main.py)):

1. `alembic upgrade head` updates the database tables to the newest version.
2. The settings are checked. The API refuses to start if they are unsafe, for example a secret key shorter than 32
   characters, or no password while the app is open to the network.
3. The admin user is created from `.env` if it does not exist.
4. The routes are ready under `/api/v1`.

**The worker** ([workers/main.py](../backend/app/workers/main.py)):

1. It removes old sandbox containers whose session does not exist any more.
2. It marks jobs that were running before a crash as `interrupted`.
3. It starts its job slots: 2 main slots (any job) and 1 short slot (only quick jobs).
4. It starts small loops in the background:
   - the **janitor** (every 30 s) finds dead jobs
   - the **idle check** (every 60 s) stops sandboxes that nobody used for 30 minutes
   - the **RPC server** answers file questions from the API ([section 19](#19-the-files-changes-and-terminal-panel))
   - the **alive signal** (every 10 s) tells the app that a worker is online

---

## 4. Sign-in

Code: [api/auth.py](../backend/app/api/auth.py), [core/security.py](../backend/app/core/security.py)

1. The user sends an email and a password.
2. Limits are checked first: 30 tries per minute per address, and 10 wrong passwords per account in 15 minutes.
3. The password is compared with an **argon2** hash. For an unknown email the code still checks a fake hash, so an
   attacker cannot learn from the time which emails exist.
4. The user gets a signed cookie (a JWT, valid for 12 hours). JavaScript cannot read it (`httpOnly`).

**Every later request passes these gates:**

```
request → gets an ID → origin check (stops CSRF) → cookie check → does this project belong to this user? → the route
```

Every error has the same shape: `{"error": {"code": "...", "message": "...", "details": ...}}`.

---

## 5. Creating a project

A project can come from a **git URL**, a **zip file** or an **empty template**.

1. The API saves a `projects` row with status `importing`, and an `import_project` job, in one database transaction.
2. The worker makes a Docker **volume** (a private disk) for the project.
3. It starts a short-lived helper container and fills `/workspace/repo`:
   - git: `git clone`. A private token is kept only in Redis, for at most 10 minutes, and deleted when the import ends.
   - zip: unpacked by a safe script, with **no network**
   - template: a few starter files
4. It looks at the files and finds the project's check commands ([sandbox/detect.py](../backend/app/sandbox/detect.py)):

   | It finds | It will use |
   |---|---|
   | `pyproject.toml` or `requirements.txt` | `pip install`, `ruff`, `mypy`, `pytest` |
   | `package.json` | `npm`, `pnpm` or `yarn` with the `lint`, `typecheck`, `test` and `build` scripts |
   | `.agent/agent.yaml` | the commands written there |

5. The project becomes `ready` (or `failed`, with a message).

These check commands are important: later **they decide if the agent's work is right**.

---

## 6. The user sends a message (API)

`POST /api/v1/sessions/{id}/messages` ([api/sessions.py](../backend/app/api/sessions.py))

1. **Double-click check.** The request has an idempotency key. If the same key comes twice, the second one changes nothing.
2. **Lock the session row.** If the agent is already working here, the answer is `409 session_busy`.
3. **Check the user's limits** (for people who signed up; the admin has none).
4. **Read the text.** Find the mode (ask, plan or build), a command such as `/test`, and files named with `@`.
5. **One transaction** saves four things together:
   - the message
   - a `run_session_turn` job
   - the session status `running`
   - the first event, `message.created`
6. The API answers **202 Accepted** at once. The work has not started yet.

**Why one transaction?** Either all four are saved or none. There is never a message without a job, or a job without a
message.

---

## 7. The worker takes the job

Code: [jobs/queue.py](../backend/app/jobs/queue.py)

The queue is a Postgres table. A free slot asks for the next job with this kind of SQL:

```sql
UPDATE jobs SET status = 'running', ...
WHERE id = (SELECT id FROM jobs WHERE status = 'queued' ... FOR UPDATE SKIP LOCKED LIMIT 1)
```

`FOR UPDATE SKIP LOCKED` means: lock this row, and if another worker has already locked one, skip it. So **two workers
never take the same job**.

- **Short jobs go first** (imports, deletes, terminal commands) and have their own slot. They never wait behind a long
  agent turn.
- **Heartbeat:** a running job writes "I am alive" every 20 seconds. After 120 seconds without it, the janitor marks
  the job as `interrupted`.
- **Automatic retry** is only for safe jobs, such as imports (3 tries). An agent turn is **not** retried
  automatically, because it costs money and may have changed files. The user presses Resume.

---

## 8. The turn starts

Code: [agent/session_turn.py](../backend/app/agent/session_turn.py)

`SessionTurn` is the manager of one message. It does this in order:

1. **Load** the session, project, message, model settings and saved provider keys.
2. **Build the history.** The last 6 messages are kept word for word. Older ones are folded into a short summary by a
   small model, so long chats stay cheap.
3. **Start listening for Stop.**
4. **Open the sandbox.** Start or reuse the session's container. Create its git worktree on a new branch
   `agent/<short id>`. The user's main branch is not touched.
5. **Choose the path:**

```mermaid
flowchart TD
    T[Turn starts] --> C{What is it?}
    C -->|approved plan| PT[Run the plan's tasks]
    C -->|retry a failed task| RT[Run it with the rescue model]
    C -->|resume| RS[Continue the unfinished task]
    C -->|/test /review /compact| CMD[Run the command]
    C -->|ask mode or no project| ASK[Answer, change no files]
    C -->|normal message| IN[Intake]
    IN -->|question| ASK
    IN -->|big work or plan mode| PL[Write a plan and wait for the user]
    IN -->|small work| ONE[Run one task]
```

In **ask** mode the model gets only 5 read-only tools, so it cannot change files.

If the session has **no project** and the user asks to build something new, the backend creates an empty project first.

---

## 9. Intake: what does the user want?

Code: [agent/intake.py](../backend/app/agent/intake.py), [agent/repo_scan.py](../backend/app/agent/repo_scan.py)

Intake looks at the request in up to three stages. Each stage costs a little more, so it stops when it knows enough.

| Stage | Who does it | What it does |
|---|---|---|
| 1. Triage | small model | Reads the message. Guesses the type (feature, bugfix, question, docs, ...) and gives search words. |
| 2. Scan | plain code, no AI | Searches the project for the files this request is about. |
| 3. Analysis | cheap open model | Reads the best files. Says which files will change, how hard it is, which risks there are. |

Then plain code checks the answer against the real project: do these files exist, how many are there, is a risky path
such as login or payments touched?

A question stops after stage 1. A small, low-risk change skips stage 3. If a stage fails, the result of the stage before
is used.

**In our example:** type `feature`, 2 files, not hard, no risk, no plan needed.

---

## 10. Plan: split big work into tasks

Code: [agent/plans.py](../backend/app/agent/plans.py)

A plan is made when the user picks plan mode, or when intake says the work needs one. A **small task (up to 3 files) skips
the plan**, because planning would cost more than the work.

1. A planner model reads the project with read-only tools. New projects and hard requests get the strongest planner.
2. It returns a specification and a list of tasks (at most 30). Each task has a title, the files, acceptance checks and
   the tasks it depends on.
3. The backend saves it, sends `plan.proposed`, and the session waits: `waiting_approval`.
4. The user can **approve** it, **edit** the tasks, or **reject** it with feedback.
5. After approval a **new job** starts. Tasks run one at a time, in dependency order.

Each new task starts cheap again, even if the task before it needed an expensive model.

---

## 11. Route: which model does the task?

Code: [router/engine.py](../backend/app/router/engine.py), rules: [config/routing.yaml](../backend/config/routing.yaml)

The router is **a list of rules, not an AI**. It costs nothing, and the reason for each choice is saved. It reads the
rules from top to bottom and the first match wins:

| Rule | When | Who works |
|---|---|---|
| R1 | A plan must be written | planner |
| R2 | Risky: auth, crypto, payments, migration, concurrency, public API, security | frontier model, and a review is required |
| R3 | Docs, titles, summaries | small model |
| R4 | Hard devops work | frontier model for devops |
| R5 | Hard, more than 8 files, or many modules | a frontier **advisor** writes the approach, then an open model does the work, and a review is required |
| R6 | Ask mode | ask model |
| R9 | Everything else | **open model** |

The rule gives a **role**, not a model. The role is then changed into a real model by the **registry**
([registry/registry.py](../backend/app/registry/registry.py)). It walks through the role's list in
[models.yaml](../backend/config/models.yaml) and takes the first one that has a key, is healthy and is allowed.

There are three profiles: `hybrid` (the default, cheap first), `frontier_only` and `open_only`. The user can change this
per session. A fourth one, `fake`, uses scripted answers for tests and costs nothing.

**In our example:** no special rule matches, so R9 picks the open model (first in the list: DeepSeek V4.1 Flash). Its
budget is 40 steps, 2 failed checks, and $0.15.

---

## 12. The agent loop: the model does the work

Code: [agent/orchestrator.py](../backend/app/agent/orchestrator.py) (one task),
[agent/runner.py](../backend/app/agent/runner.py) (one run), [agent/loop.py](../backend/app/agent/loop.py) (the steps)

**First the model gets its messages**, always in this order:

1. The rules for its role (from [agent/prompts/](../backend/app/agent/prompts/))
2. The project: `AGENTS.md`, README, and a map of the code
3. The task, with the acceptance checks
4. A **task pack**: up to 4 files that probably matter, so the model does not spend steps looking for them

The first messages do not change during the run. This lets the provider **cache** them, and cached text is much cheaper.

**Then the loop runs:**

```mermaid
flowchart TD
    S[New step] --> ST{Stop pressed?}
    ST -->|yes| END1[End: cancelled]
    ST -->|no| BU{Budget left?}
    BU -->|no| END2[End: budget]
    BU -->|yes| CO[Shorten the conversation if it is too long]
    CO --> CALL[Call the model, stream the text]
    CALL --> COST[Save the cost]
    COST --> TOOL{Did it ask for tools?}
    TOOL -->|yes| RUN[Run them in the sandbox]
    RUN --> LOOP{Going in circles?}
    LOOP -->|no| S
    LOOP -->|yes| END3[End: loop]
    TOOL -->|finish| END4[End: ready for the checks]
```

The model never touches the files itself. It only says "I want `read_file` on `app/items.py`". The backend runs the tool
and gives back the result. Then the model decides the next step.

**How the loop stays cheap and does not get lost:**

- **Hide old results.** Only the newest 3 tool results stay in full. Older ones become one line. File views are kept a
  little longer (up to 40,000 characters).
- **Compaction.** When the conversation fills 70 % of the model's memory, it is summarised.
- **Loop detector.** The same action again and again with no progress ends the run.
- **Reminders.** After 8 steps with no file changed, the model is told to start writing. When the tests passed and nothing
  changed since, it is told to finish.

---

## 13. Tools and the sandbox

### The tools

Code: [agent/tools/](../backend/app/agent/tools/)

| Kind | Tools |
|---|---|
| Read | `read_file`, `list_dir`, `search`, `repo_map`, `git_diff` |
| Write | `write_file`, `str_replace` |
| Run | `bash`, `run_tests` |
| Other | `todo_write` (visible to-do list), `ask_user`, `finish` |

What happens for each tool call:

1. The arguments are checked. Wrong arguments come back to the model as an error that it can fix.
2. For an edit, the model must have **read the file first**, and the file must not have changed since. The backend
   compares a SHA-256 fingerprint. So the agent never overwrites something that it has not seen.
3. For `bash`, the **command policy** decides ([sandbox/policy.py](../backend/app/sandbox/policy.py)):

   | Result | Examples |
   |---|---|
   | allow | `pytest`, `npm install`, `git status` |
   | ask the user | `git push`, `curl ... \| sh`, `rm -rf` outside the project |
   | deny | `sudo`, `docker`, publishing packages, writing to `/etc` or `/usr` |

4. It runs in the sandbox. The output is streamed to the browser.
5. Long output is cut before the model sees it. The end is kept, because errors are usually at the end.

### The sandbox

Code: [sandbox/manager.py](../backend/app/sandbox/manager.py), [sandbox/workspace.py](../backend/app/sandbox/workspace.py)

```
volume of the project
├── /workspace/repo                      the main copy (default branch)
└── /workspace/.worktrees/<session id>   this session's copy (branch agent/<short id>)
```

- One container per session. It runs as a normal user, not root, with no special rights.
- Limits: 2 CPUs, 4 GB memory, 512 processes.
- It is stopped after 30 minutes without use, and starts again when needed. The files are on the volume, so they stay.
- A command that takes too long is stopped together with all the programs it started.

---

## 14. Checks: is the work right?

When the model says `finish`, **the backend does not believe it**. It checks in three layers.

### Layer 1: the verifier (real commands)

Code: [agent/verifier.py](../backend/app/agent/verifier.py)

```
setup → build → lint → typecheck → test → acceptance
```

- It stops at the first failure.
- `setup` (installing packages) runs only when the package files changed.
- `acceptance` is the task's own list of checks from the plan.
- No AI is used here. The project's own tools decide.

### Layer 2: the logic check (another model tries to break it)

Code: [agent/logic_check.py](../backend/app/agent/logic_check.py)

Tests can pass while the logic is still wrong. So for features, bug fixes, new projects and risky tasks:

1. A checker model reads **only the request** and writes what the code must do.
2. It writes up to 3 test files that try to break the change. When possible it is from another model family, because the
   same model often makes the same mistake twice.
3. The tests run in the sandbox.
4. If one fails, the failure must be **confirmed** before it counts. This stops wrong alarms.

### Layer 3: the review (a model reads the diff)

Code: [agent/review.py](../backend/app/agent/review.py)

A review costs money, so it runs only when: the rule asks for it, the task is risky, the diff is over 400 lines, the logic
check had nothing to test, or the task is in the random 10 % sample. Required and risky reviews use a frontier model. The
others use a cheap one.

### All passed

The backend makes a git commit, `agent: <task title>`. This is a **checkpoint**: Undo can go back to it. The task is
`passed`.

---

## 15. When a check fails: retry or move up

Code: [agent/escalation.py](../backend/app/agent/escalation.py), [agent/progress.py](../backend/app/agent/progress.py),
[agent/judge.py](../backend/app/agent/judge.py)

This is the heart of the project. A failure does not mean "call the expensive model". The backend first asks: **is the
model getting closer?** It compares this failure with the ones before it.

| What it sees | What it does |
|---|---|
| First failure | Give the error back to the same model, try again |
| Fewer failing tests (progress) | Try again, up to 2 extra tries |
| The same error again | Stuck: move up |
| Tests that passed before now fail | Move up |
| A different error, not clear if better | Ask a tiny **judge** model for advice (at most 2 times per task) |
| The sandbox is broken (no disk, no network) | Do **not** move up. A better model cannot repair this. |

**Moving up is also done in cheap steps.** Each step is tried at most once:

```mermaid
flowchart TD
    ST[Open model is stuck] --> Q{Loop, budget used up<br/>or memory full?}
    Q -->|yes| FR[One fresh start<br/>with the same model]
    Q -->|no| SM{Small task?<br/>3 files or fewer}
    FR -->|fails again| SM
    SM -->|yes| CH[Cheap executor<br/>Claude Haiku]
    SM -->|no| AD[A strong model writes a short plan,<br/>another open model does the work]
    CH -->|fails| FX[Frontier model does the work]
    AD -->|fails| FX
    FX -->|fails| US[Stop and ask the user:<br/>retry, skip or stop]
```

**The handoff.** The next model does not start from zero. It gets a short note: the task, what was changed, which error is
left, and what was already tried. It does not get the whole old chat, because that is expensive and confusing.

**The reasons have codes**, saved in the `escalations` table:

| Code | Meaning |
|---|---|
| E1 | A check failed with a new error: try again |
| E2 | The same error again, or no tries left |
| E3 | The task does not fit the plan: plan again, once |
| E4 | Going in circles |
| E5 | The step, token or cost budget of the run is used up |
| E6 | The conversation is too long |
| E7 | The model cannot be used (broken tool calls, or not reachable): switch the model once |
| E8 | The review found a blocking problem |
| E9 | No open model can be reached |
| ENV | The sandbox has a problem |

**Hard limits per task:** 8 failed checks or 30 minutes. After that, the same run gets no more tries: the task moves up, or
stops if the frontier model is already working.

If the frontier model fails too, the agent stops and is honest about it. The user can **retry** (with the strongest
"rescue" model), **skip** the task or **stop** the plan.

---

## 16. The turn ends

1. A summary event is sent: changed files, test results, cost, and which models worked.
2. The assistant's message is saved.
3. After the first message, the session also gets a title, written by a small model.
4. The session gets its last status:

| Status | Meaning |
|---|---|
| `idle` | Finished, ready for the next message |
| `waiting_approval` | The user must decide something |
| `stopped` | The user pressed Stop, or a budget ended |
| `failed` | It did not work |
| `interrupted` | The server restarted in the middle; Resume continues |

The changes stay on the session's own branch. They reach the main branch only when the user clicks **Merge**, or GitHub
when the user clicks **Push**.

---

## 17. How the browser sees everything live

Code: [events/writer.py](../backend/app/events/writer.py), the `/events` route in
[api/sessions.py](../backend/app/api/sessions.py)

Everything the agent does is an **event**: `routing.decision`, `tool.started`, `file.changed`, `cost.updated`,
`task.status`, and so on.

```mermaid
sequenceDiagram
    participant K as Worker
    participant D as Postgres
    participant R as Redis
    participant A as API
    participant B as Browser
    B->>A: open the event stream (SSE)
    A->>R: listen to this session
    A->>D: read events that the browser missed
    A-->>B: send the missed events
    K->>D: save event number 42
    K->>R: publish event number 42
    R-->>A: event number 42
    A-->>B: event number 42
```

- **SSE** (Server-Sent Events) is a simple one-way stream from server to browser. We need only one way, so it is simpler
  than WebSockets.
- Each event has a number (`seq`) in its session: 1, 2, 3, ...
- **Save first, then publish.** If the browser loses the connection, it says "my last one was 40", and the API sends 41
  and 42 from the table. Nothing is lost.
- The API listens to Redis **before** it reads the table, so no event can fall in the gap.
- Model text is sent in small groups (every 250 ms or 400 characters), not one event per word.

---

## 18. Stop, resume, approve, retry

| Action | What happens inside |
|---|---|
| **Stop** | The API sets a Redis key and publishes a signal. The worker sees it, stops the model call and kills the running command. Finished files stay. |
| **Resume** | Allowed after interrupted, stopped or failed. A new job sends the last message again and continues the unfinished task. |
| **Approve a command** | The worker writes an `approvals` row and waits. The API saves the answer. The worker looks every half second and goes on. The answer can count once or for the whole session. |
| **Approve a plan** | The tasks are created and a new job starts. Nothing waits in memory, so a restart loses nothing. |
| **Retry a failed task** | A new job runs it with the rescue model (Claude Fable in the hybrid profile). |
| **Undo** | Git goes back to the checkpoint before the last task. |

If two clicks come at the same time, only the first one counts. The database update has the condition "only if it is
still pending".

---

## 19. The files, changes and terminal panel

Code: [rpc.py](../backend/app/rpc.py), [sandbox/session_ops.py](../backend/app/sandbox/session_ops.py)

The browser wants to see files, but the API has no access to Docker. Only the worker has it. So the API asks the worker
through Redis:

```
API → puts a request in a Redis list → worker takes it → reads the file in the sandbox → puts the reply in Redis → API
```

This is an **RPC** (remote procedure call): a call that waits for an answer. It waits up to 30 seconds. If no worker
answers, the user sees "worker unavailable".

It is used for the file tree, open and save a file, changes, revert, undo, merge and push.

**Terminal commands** are different: they can take long and have live output. So they are a job in the queue, and their
output comes as events.

---

## 20. One model call, in detail

Code: [llm/client.py](../backend/app/llm/client.py)

Every call to every AI model goes through one class, `ModelClient`.

1. **Choose the endpoint.** The same model can have several hosts. Take the first one with a key and good health.
2. **Wait for a free place.** Each host allows only so many requests per minute. A counter in Redis (a token bucket)
   keeps us below that.
3. **Prepare the request.** Tools are sorted by name and the cache marks are set, so the start of the request is always
   the same and the provider's cache works.
4. **Stream the answer.** Text goes to the browser at once. Tool calls are collected.
5. **If it fails:**

   | Problem | Answer |
   |---|---|
   | Too many requests, or a server error | Wait and try again: 1 to 16 seconds, at most 5 tries |
   | This key is at its limit | Use the spare key at once |
   | Still failing | Mark the host as unhealthy for 5 minutes and use the next one |
   | The account has no credit | Leave this host out for 60 minutes |
   | The host sends nothing for a long time | Give up on it and use the next one |

6. **Count the tokens and the price**, and save them in `llm_calls`.

**One run keeps one model.** Changing the model in the middle would lose the cache and confuse the work. If the model
dies, the run ends and the next run gets another model, with a handoff note.

**`LLM_MODE=fake`** replaces all of this with scripted answers. Automated tests use it, so they never cost money.

---

## 21. Money: cost and budgets

Code: [llm/budget.py](../backend/app/llm/budget.py), [llm/pricing.py](../backend/app/llm/pricing.py),
[agent/store.py](../backend/app/agent/store.py)

**The price of one call:**

```
new input × price + input from the cache × cheap price + input saved to the cache × price + output × price
```

For every call three numbers are saved:

- what was really paid
- the list price (some hosts are free trials)
- what it **would have cost** with a frontier model. This is how the app shows "you saved this much".

**Before every model call**, five budgets are checked. A used-up **run** budget ends only that run, and the task may move up
(E5). Any other used-up budget stops the work and asks the user:

| Budget | Default |
|---|---|
| Run | open model $0.15, frontier model $1.50 |
| Task | $2 |
| Session | $10 |
| User, per month (people who signed up) | $1 |
| Whole app, per month | $100 |

The cost rows stay when a session is deleted. So nobody can reset a budget by deleting a chat.

---

## 22. The database tables

Code: [db/models.py](../backend/app/db/models.py)

```
users → projects → sessions → messages, events, approvals, plans, tasks
                                                                  │
                          tasks → runs → tool_calls, llm_calls ◄──┘
                          tasks → routing_decisions, verifications, escalations
```

| Group | Tables | What for |
|---|---|---|
| People and work | `users`, `projects`, `sessions`, `messages` | The basics |
| Agent work | `plans`, `tasks`, `runs`, `tool_calls` | What was planned and done |
| Decisions | `routing_decisions`, `verifications`, `escalations`, `approvals` | **Why** something happened |
| Money | `llm_calls`, `sandbox_runs` | What was used |
| System | `events`, `jobs`, `model_health`, `settings` | Live stream, queue, health, saved settings |
| Evaluations | `eval_runs`, `eval_results` | Comparing model setups |

IDs are **ULIDs**: unique like a UUID, but they also sort by time.

---

## 23. Safety

| Danger | Protection |
|---|---|
| The agent runs bad code | It runs in a sandbox: not root, no special rights, limited CPU, memory and processes |
| The agent damages the project | Own git branch per session, a checkpoint per task, Undo |
| A dangerous command | The policy: allow, ask or deny. It is only a help. **The sandbox is the real wall.** |
| Secret files (`.env`, `*.pem`, `*.key`) | Hidden from the model and from the panel, unless the user allows it |
| API keys in the database | Encrypted. The API shows only the last 4 characters |
| Secrets in the logs | Removed by patterns before a line is written |
| A git token | Never in the database or the logs. Push runs from a clean git folder, so a changed project cannot steal it |
| Another website sends requests as the user (CSRF) | Origin check and `SameSite` cookie |
| Guessing passwords | Limits on wrong tries |
| One user reads another user's project | Every route checks the owner and answers 404 |

---

## 24. What happens when something breaks

| What breaks | What the backend does |
|---|---|
| The browser closes | Nothing stops. The worker goes on. The events are there when the user comes back. |
| The worker dies | No heartbeat → the job is `interrupted` → the user presses Resume |
| Redis restarts | Live updates stop for a moment; the events are safe in Postgres. A turn that needs Redis at that moment can fail, and the user presses Resume. |
| An AI host is down | The next host, then the next model |
| All open models are down | E9: a small task goes to the cheap executor, a bigger one to the frontier model |
| The sandbox was removed | It is made again. The files are on the volume. |
| The intake model fails | The request is treated as a normal feature |
| The logic check itself fails | It is recorded as skipped and the task goes on |
| The user clicks Send twice | The idempotency key makes it one job |

The general rule: **a helper that fails must not stop the main work, and unfinished work is never shown as finished.**

---

## 25. Evaluations: proving that it works

Code: [evals/runner.py](../backend/app/evals/runner.py), [evals/stats.py](../backend/app/evals/stats.py)

Is "cheap first" really as good as "always expensive"? The evaluation measures it:

1. Take a set of small projects, each with a task and **hidden tests**.
2. Run the same task with each profile (`hybrid`, `frontier_only`, `open_only`).
3. When the agent is done, copy in the hidden tests and run them. The agent never saw them.
4. Save: solved or not, cost, time, number of escalations.
5. Compare the profiles with statistics (McNemar test and bootstrap), to see if a difference is real or only luck.

A **false pass** is counted too: our own checks said "passed", but the hidden tests fail. This tells us how much we can
trust our checks.

Each evaluation has a cost limit. When it is reached, the rest is skipped.

---

## 26. The second setup: the public site

The normal setup is Docker Compose on one computer. There is also a second setup for a free public site
([deploy.md](deploy.md), [ADR 0048](adr/0048-free-public-site-hosted-sandboxes.md),
[ADR 0049](adr/0049-hosted-sandboxes-at-vercel.md)). The code is the same; only the settings change:

| Part | Normal | Public site |
|---|---|---|
| Worker | Its own container | Inside the API process (`WORKER_IN_API`), to save memory |
| Sandbox | Local Docker | Small virtual machines at Vercel (`SANDBOX_BACKEND=vercel`) |
| Database | Postgres container | Neon (hosted Postgres) |
| Users | One admin | People can sign up, with limits on messages, projects and computing time |

This works because the rest of the code talks only to a `SandboxManager`.
[sandbox/hosted.py](../backend/app/sandbox/hosted.py) is another version of the same class.

---

## 27. The whole example in one table

"Add a `?q=` search filter to the `/items` list." This is how it would go if the first try has one mistake:

| # | Where | What happens |
|---|---|---|
| 1 | Browser | The user clicks Send |
| 2 | API | Saves the message, the job and the event. Answers 202. |
| 3 | Worker | Takes the job from the queue |
| 4 | Worker | Starts the sandbox, makes the worktree and the branch |
| 5 | Intake | Small model: "feature". Code search finds `items.py` and `test_items.py`. Small change, no plan. |
| 6 | Router | Rule R9: open model, budget $0.15 |
| 7 | Loop | The model reads the two files, edits them, runs the tests, calls `finish` |
| 8 | Verifier | lint passes, typecheck passes, **one test fails** |
| 9 | Decision | First failure (E1): the error goes back to the same model |
| 10 | Loop | The model repairs it and calls `finish` again |
| 11 | Verifier | Everything passes |
| 12 | Logic check | Another model tests an empty `q`, capital letters and no result. No problem found. |
| 13 | Review | Not needed: small and not risky (and not in the 10 % sample) |
| 14 | Git | Commit `agent: Add search filter to items` |
| 15 | End | Summary, cost, status `idle`. The user looks at the changes and clicks Merge. |

The browser saw every one of these steps live. No frontier model was used.

---

## 28. Folder map

All paths are inside [backend/app/](../backend/app/).

| Folder or file | What is inside |
|---|---|
| `main.py` | Starts the FastAPI app |
| `api/` | All routes: auth, projects, sessions, plans, workspace, models, usage, evals, keys, settings, health |
| `core/` | Settings, security, errors, logging, Redis, encrypted keys, user limits |
| `db/` | Database models and connection |
| `jobs/` | The job queue |
| `workers/` | The worker process and its job handlers |
| `agent/` | The agent: turn, intake, plans, orchestrator, loop, verifier, logic check, review, escalation |
| `agent/tools/` | The 12 tools |
| `agent/prompts/` | The text instructions for each role |
| `router/` | The rules that pick a role |
| `registry/` | Models, hosts, prices, health, saved changes |
| `llm/` | Model calls, cost, budgets, rate limits, cache, the fake model |
| `sandbox/` | Containers, git, command policy, check detection |
| `events/` | The event log and the transcript |
| `rpc.py` | Questions from the API to the worker |
| `evals/` | Evaluation runs and statistics |

The settings that you can change without code are in [backend/config/](../backend/config/): `models.yaml` and
`routing.yaml`. For more on routing and escalation, see [workflow-overview.md](workflow-overview.md) (older, but with more
diagrams on that part).

---

## 29. For the interview

### Say this in one minute

> I worked on a web app where an AI agent writes code for you. The special part is the cost. Most tools use an expensive
> model for everything. We start with a cheap open model, and the project's own tests decide if the work is right. Only
> when the cheap model is stuck do we move up to a stronger one, step by step.
>
> The backend has a FastAPI server and a separate worker. The API saves the message and a job in Postgres and answers at
> once. The worker takes the job, opens a Docker sandbox with its own git branch, and runs the agent: understand, plan,
> choose a model, work, check. Every step is saved as an event and streamed live to the browser. If the server crashes,
> the saved work is still there, and the user can resume.

### Questions they may ask

**Why not run the agent inside the API request?**
It can take many minutes. The request would time out, and a closed browser would kill the work.

**Why a queue in Postgres and not Celery or RabbitMQ?**
The message and the job are saved in the same transaction, so they can never disagree. It is also one system less to run.
`FOR UPDATE SKIP LOCKED` makes it safe with many workers. For a very high number of jobs per second, I would choose a real
message queue.

**Why SSE and not WebSockets?**
The data goes one way, from server to browser. SSE is normal HTTP and reconnects by itself. With the event number we send
again what was missed.

**How do you know that the AI's code is right?**
We do not trust the model when it says "done". We run the project's build, lint, type check and tests. Then another model
tries to break it. Risky changes also get a review.

**How do you choose the model?**
With simple rules in a YAML file, not with another AI. It is fast, free, and we can always explain the choice.

**When do you use the expensive model?**
For risky work such as login or payments at once. For other work only when there is proof that the cheap model is stuck,
like the same error twice.

**How do you stop it from running forever or costing too much?**
Limits on steps, tries, time and money, checked before every model call. Also a loop detector.

**How is it safe to run AI-written code?**
In a container with no root, no special rights and limited resources. It works on its own git branch, so everything can
be undone.

**What was the hardest part?**
Deciding if a failure means "try again" or "use a stronger model". We compare each failure with the ones before: fewer
failing tests means progress, the same error means stuck.

**What would you improve?**
For many users: more worker machines, and stronger isolation than normal containers, such as small virtual machines. The
public setup already goes in this direction.

Say only what you did yourself as "I", and use "we" for the rest. If you do not know an answer, open the file named in
that section and look: every part above has a link to its code.
