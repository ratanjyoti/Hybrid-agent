# ADR 0038: A new session starts with no project; a build request gets a new project

- Status: accepted (owner's choice, 2026-12-14)
- Date: 2026-12-14
- Changes:
  - plan 7.4 Home: "project picker (last used project by default)" and the starter chips;
  - plan 7.4 sidebar: sessions are grouped by project;
  - ADR 0008: General chat (renamed "No project", and it can now start a project);
  - plan 4.6: event table, one new event;
  - `session_turn.py`, `api/projects.py`, Home, the sidebar and the session composer.

## Context
The owner started a new session and asked "create a project for a Ludo game". The agent worked inside an existing
project instead.
- Home preselected the last project used (plan 7.4), and remembered it between visits. A new request therefore went into
  whatever project was picked last. The intake even classified the request as `new_project`, but there was no fresh
  project to build it in, so it was built inside the existing repository.
- General chat (ADR 0008), the only way to start without a project, can only answer. It cannot build anything.
- The QA pass of the same day also found that General chat sessions never appear in the sidebar (finding
  ask-chat-01): the sidebar builds its groups from `GET /projects`, which hides the chat project.

The owner was asked and chose the "fresh, smart" option: no project is preselected; questions get an answer; a request
to build something new gets a new, empty project named after it; an existing project is used only when picked.

## Decision
- **Home starts with no project.** The picker's first item is "No project" (it replaces "General chat (no
  project)"). Home no longer remembers the last project. A project is preselected only once, when handed over by
  "Open" on the Projects page, a project just created, or `/clear` in a project's session (`homeProject` in the UI
  store, taken by Home and then cleared).
- **The Mode picker shows with no project.** Ask mode only answers, as General chat did. Plan and build mode run the
  intake's triage first.
  - The triage gets a header that says no project is open (`NO_PROJECT_HEADER`). A request to build something new
    that should become files is `new_project`. A snippet, an explanation, or a fix of code pasted into the message is
    `question`.
  - **`new_project`:** the turn makes a new project from the blank template and moves the session into it. Then the
    normal build path runs: a new project is always planned, so the plan waits for approval as for any new project.
    - The project's name is the session title the turn is making. For a follow-up message, it is a title made from
      the message and the triage's summary.
    - The import runs inside the turn (`Workspace.import_template`, as the evaluation runner does), not as a queued
      job. So it never waits behind other sessions' turns in the 2-slot job queue (QA finding projects-import-2).
    - The triage is reused by the intake, so there is no second triage call.
    - A sandbox that an earlier turn of the chat made on the "no project" workspace is removed, with its worktree. The
      session's worktree fields are reset, so the next sandbox is made on the new project.
  - **Anything else** (a question, or a change to code the user has not shared) is answered where it is. No project
    is made.
  - A triage that no model answered never makes a project: the request is answered.
- **New event `session.project`** `{project_id, project_name, from_project_id, reason}`. The transcript shows
  "Started a new project, *name*, for this request" with a link to the project. The web app then refreshes the session,
  the project lists and the sidebar.
- **Sidebar:** sessions with no project have their own "No project" group, first. `GET /projects/chat` reads the
  workspace without creating it (404 before first use). `POST /projects/chat` still creates it.
- **Name:** the hidden workspace is now called "No project" (`CHAT_NAME`). One made before is renamed the first time it
  is read.
- **Starter chips:** with no project: "Build a Ludo game", "Build a Next.js todo app", "Explain how HTTPS works",
  "Compare Python and Go". With a project: "Explain this codebase", "Add tests to this project", "Fix failing tests",
  "Review the code". "Build a Next.js todo app" moved, because inside a project it would build there.

## Alternatives
- **Always General chat** (answers only, the user creates a project first). Rejected by the owner: building something
  new would still take extra steps.
- **Always a new project** for every new session. Rejected by the owner: questions would also create projects.
- **Decide in the browser** (no model call). It cannot tell a question from a build request reliably. The triage is
  one small-model call that build turns already make.

## Consequences
- A plan or build session with no project makes one triage call before it answers. That call is free on the NIM
  models and costs well under a cent on Claude Haiku. Ask mode makes no extra call.
- A wrong `new_project` triage makes an empty project. It can be deleted on the Projects page. A wrong `question`
  triage gives an answer, and the user can pick a project or ask again.
- Sessions that move keep their earlier messages and cost. Deleting the new project deletes its sessions, including
  this one.

## Tests
- Integration `tests/integration/test_no_project.py`:
  - a build request: a new project ("Ludo Game"), the session moved, the plan made in a sandbox on the new volume,
    one triage, and the transcript note;
  - a question: answered, no project made;
  - ask mode: answered, no triage;
  - a follow-up build request in a chat that already had a sandbox: moved, and the sandbox now mounts the new volume.
- Integration `test_m8_api.py`: `GET /projects/chat` is 404 before use and 200 after, and an old "General chat" is
  renamed.
- Web unit: the reducer's `session.project` note; the sidebar's "No project" group (first, and shown with no projects).
- E2E (demo mode): Home starts with "No project"; a question there is answered, and its session is highlighted in the
  sidebar's "No project" group.
