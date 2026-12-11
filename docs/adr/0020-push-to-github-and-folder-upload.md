# ADR 0020: Push a session to GitHub, and upload a folder

- Status: accepted
- Date: 2026-12-11
- Changes:
  - brings plan P2 ("create PRs") forward, in a smaller form: push a branch, and the user opens the pull request on
    GitHub;
  - plan 7.4 (new project dialog): adds a folder upload.

## Context
- **The owner's request:** "where to give the repo or the folder ... give that option on frontend and push".
- **Adding a project.** The app could already import a Git URL, a zip or a template. But:
  - the home page showed those choices only when there were no projects;
  - a folder had to be zipped by hand.
- **Changes stayed in Docker.** The app could merge a session's branch into the project's own copy, but there was no
  way to send it back to GitHub:
  - the clone token is not kept;
  - `git push` from the agent needs an approval and has no credentials.

## Decision
- **Push to GitHub** (`POST /api/v1/sessions/{id}/push`, worker op `push`). It is in the Changes tab, next to "Merge
  into main", and in the session's ⋯ menu.
  - **Commit.** The session's work is committed as a checkpoint, with the user's message.
  - **Push.** The session branch is pushed as the chosen branch, from a short-lived container with network access.
  - **Remote.** The default is the project's repository. Projects from a zip or a template take any `https://`
    address, which is then remembered. Credentials in the URL and other schemes are refused.
  - **Branch.** The default is the session branch (`agent/<id>`). A checked name is allowed. There is **no force
    push**: a branch with other commits is refused with a clear message.
  - **Token.** It comes from the form, or else from the server's `GITHUB_TOKEN`.
    - It is handed over like the clone token: a Redis key with a 120 s life, read once (GETDEL) by the worker.
    - Git gets it through `GIT_ASKPASS` for that one command.
    - It is never stored, put in git config or logged, and it is removed from error text.
  - **Result.** On GitHub, the reply links to the branch and, when the branch shares history with the project's
    repository, to GitHub's "open a pull request" page. Nothing is merged on GitHub by the app.
  - **Who knows about the server token.** `/auth/me` gains `has_github_token`, so the form knows whether a token is
    needed.
- **Folder upload.** The "Folder or zip" tab can pick a folder.
  - The browser zips it with its own deflate (`CompressionStream("deflate-raw")`, `frontend/src/lib/zip.ts`), with no
    new dependency.
  - Left out: `.git`, `node_modules`, virtual environments, caches and `.env` files (`.env.example` stays). The server
    skips the same folders anyway.
  - The result goes through the existing zip upload and safe unzip.
- **Visible choices.** The home page always shows "Add a project: GitHub repo · Folder or zip · Template". The tabs are
  renamed to match.

## Consequences
- **Owner's control.** Code leaves the sandbox only when the owner presses Push. The agent itself still cannot push
  (the `git push` approval rule is unchanged).
- **Token scope.**
  - A fine-grained token limited to the chosen repositories, with Contents: read and write, is enough.
  - A token in `.env` makes every push use it. Behind the Vercel tunnel (ADR 0019) anyone who signs in could then push
    to those repositories. Leave `GITHUB_TOKEN` empty there, and paste a token per push.
- **No commit history from a folder.** A pushed branch from a zip or folder project starts from the "Initial import"
  commit. It cannot be a pull request against an existing repository with unrelated history; push it to a new
  (empty) repository instead.
- **Long pushes.** The worker allows 300 s. Behind Vercel, a request that takes over 120 s may end with a gateway
  error while the push finishes.
- **Tests:**
  - `tests/integration/test_push.py`, against the real sandbox with a bare repository as the remote:
    - the push works and the token is read once;
    - a second push is a no-op;
    - a diverged branch is refused, not forced;
    - an expired token is reported;
    - the API refuses bad URLs, a token in the URL and bad branch names.
  - `tests/unit/test_core.py::test_push_links_and_errors`.
  - `frontend/tests/unit/zip.test.ts`:
    - the zip reads back byte for byte, with CRCs checked;
    - skipped paths are left out;
    - a picked folder keeps its paths.

    A zip it wrote was unpacked by the sandbox's `safeunzip.py`, and Python's `zipfile` checked it.
  - Screenshots (1440x900 and 390x844, light and dark): `home-*`, `new-project-folder-*` and `session-push-*`.
