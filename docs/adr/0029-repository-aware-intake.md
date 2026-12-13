# ADR 0029: Repository-aware intake: search the code and read it before the intake's answer is final

- Status: accepted
- Date: 2026-12-13

## Context
The intake (plan 5.1, 5.8, Appendix A.2) is one call to a small model. It saw only the user's message, the project's
languages and its file count. The project summary it was meant to get was never written: nothing filled
`settings.summary`. So `est_files`, `hard`, `risk_tags` and `needs_plan` were guesses from the wording of the request.

Those guesses decide a lot:
- `type: question` gives an ask run, which cannot edit files.
- `needs_plan` runs the frontier planner (Sonnet; Opus when `hard`).
- `risk_tags` send the task to the frontier executor with a required review (R2).
- `hard`, `est_files > 8` and `cross_module` start the Opus advisor and a frontier review (R5).
- ADR 0028's cheap ladder uses `est_files <= 3`, not cross-module and not risky.
- The logic check runs by `type`.

Nothing checked the intake against the code later. The review takes its risk from the intake's tags, not from the
diff, so a missed `auth` on a login change meant the cheapest model and no required review. The intake also never
set `cross_module`, so R5's cross-module condition fired only for plan tasks.

The owner asked for an intake that understands the relevant code before it writes its JSON, without a frontier
model on every request (the project's goal is lower cost). The plan's Phase 2 lists a scout step (P2-3); this is a
small version of it, for the intake only.

## Decision
The intake runs in three stages, and code decides how deep it goes. Code (`agent/intake.py`) is the orchestrator.
1. **Triage** (role `intake`, unchanged models). The small model reads the message, as before, and also returns
   `search_terms`: the files, names and domain words the request is about (`IntakeTriage`).
2. **Scan** (no model). One `python3 -c` call in the session sandbox runs `agent/repo_scan.py` (standard library only,
   so the sandbox image does not change). It finds:
   - candidate files, ranked by how many search terms their content and path match, at the start of a word or a
     camelCase part (`login` matches `userLogin`, not `blogin`). A term matches only where its words stand
     together, so a phrase from the triage ("todo list handler") is split into its words. A plain two-word phrase
     also stays whole, since it can name an identifier ("deep merge" finds `deepMerge`);
   - the files that import each top candidate (from import lines, approximate);
   - the paths the request names, existing or not;
   - for the best four files: the whole file when short, else its head and the lines around the matches (18k
     characters in all).

   Secret files and vendored folders are left out.
3. **Analysis** (new role `intake_analyst`). A cheap open model reads the request, the first look, the search
   results, a ctags symbol map of the candidates and the excerpts, about 6k tokens in all. It returns
   `IntakeAnalysis`:
   - the affected files (path, change, why);
   - the scope (one file to project-wide);
   - `hard` with its reason;
   - the risks, each with evidence;
   - `needs_plan`;
   - a confidence.

   The hybrid binding is DeepSeek V4.1 Flash, GLM-5.3, MiniMax M3.1 Flash and Nemotron 3.5 Super VL (free on NIM),
   then Claude Haiku (about $0.001 a call). open_only drops Haiku. The output limit is 4,000 tokens: reasoning
   models spent 2,000 on thinking before the JSON in the live check.
4. **Rules** (`finalize`, pure code). The answer is checked against the repository, and every change the rules make
   is recorded in `adjustments`:
   - Paths outside the project, secret files, folders, and files to modify that do not exist are dropped. A new
     file that already exists becomes a modification.
   - `est_files` is the number of files left, without doc files (a README line next to a code change), unless the
     change is a docs change. It decides ADR 0028's cheap path, and a README note does not make a change larger.
   - Changed code in 3 or more modules makes the change `cross_module`. Tests, docs and container folders such as
     `src/` and `app/` do not count as modules.
   - Strong paths add a risk tag: migrations and alembic folders, files and folders named auth, permissions, jwt,
     crypto, billing and the like. UI, test and doc files never do (`Login.tsx` is a page, not the login logic).
   - Type and plan rules:
     - a new project is planned;
     - a refactor of more than 5 files is planned;
     - a feature or refactor of more than 8 files is planned;
     - a quick edit of 4 or more files is a feature;
     - a docs change that edits code is a quick edit or a feature;
     - a bugfix, quick edit or docs change of at most 2 files in one module is not planned, even if the model said
       so. That saves a frontier planner call.
   - Risk words in the request (login, password, migration, payment and the like) are added only when no model read
     the code. Otherwise the analyst decides, and the words are shown to it as hints.

**Depth** (`analysis_needed`, `INTAKE_ANALYSIS=auto|always|off`, default `auto`):
- A question, and plan mode, stop after the triage. The planner reads the code itself.
- An empty repository, or a new project with fewer than 5 source files, stops after the scan.
- A small, low-risk change stops after the scan: a quick edit, bugfix or docs change of one file, with no risk, no
  plan, not hard, and at most 2 candidate files, none imported by more than 3 files.
- Every other change request gets the analysis. A failed triage always gets it.

**Fallbacks:**
- No triage: the analysis still runs on the raw message.
- No scan (no `python3`, a timeout): the triage answer goes on, with the request's risk words added.
- No analysis (no model, a timeout after 150 s in all, bad JSON twice): the same.

**What the result feeds:**
- The task row gets `cross_module`, which the intake never set before.
- `files_hint` is the user's mentions, then the analysed files that exist (at most 8). So the executor's task pack
  loads the right files.
- The planner's repo map lists the same files first.

The final `IntakeResult` keeps the old fields and adds:
- `cross_module` and `affected_files`;
- `depth` (message, scan or code), `confidence`;
- `evidence`, `adjustments` and `skipped`.

It is logged as `intake.result`.

## Alternatives
- **A frontier model for the whole intake:** correct more often, but a Sonnet call on every message costs more than
  most small tasks do today (ADR 0028).
- **An intake agent with tools (search, read) in a loop:** each step re-sends the conversation. One code-built scan
  plus one tool-free call gives the model the same files for one call's tokens, and cannot loop.
- **Rules only (keywords and paths, no model):** cheap and predictable, but they cannot tell a typo on a login page
  from a change to login logic. The rules here only check and fill in the model's answer.
- **Embeddings for retrieval:** plan P2-9 keeps them for repos over 1,000 files, and only if evaluation shows a gain.
  The word search is enough for the evaluation repos and costs nothing.

## Consequences
- **One more model call** for most change requests: free on NIM, about $0.001 on Haiku. It adds about 5 to 20 s
  before the work starts. Small one-file fixes, questions and plan mode do not pay it.
- **Routing now rests on evidence:**
  - risk from the code that changes;
  - `est_files` from a file list checked against the worktree;
  - `cross_module` from the changed modules.

  ADR 0028's cheap ladder and R5 get the inputs they assume.
- **Fewer wasted plans** (a one-line fix the triage wanted planned) and **fewer missed risks** (an auth change worded
  without "auth").
- **Weak spots that remain:**
  - The word search can miss files whose names and contents share no word with the request.
  - Importers are approximate, since they are matched by module name.
  - The review still takes its risk from the task's tags, not the diff: a diff-time risk check is a separate,
    later change.
- **Fake mode:** without a script, the demo analyst agrees with the first look it is shown, so the demo and the
  existing scenarios classify requests as before. A failed triage now also runs the analysis. New scenarios cover an
  analysis that corrects the route, and rules that drop an unneeded plan.
- **Live check (2026-12-13, the 10 evaluation tasks, hybrid profile, about $0.01 in all):** the predicted files
  were compared with the files each task's reference solution changes.
  - First run: all of them in 7 of 10 tasks. Phrases from the triage matched nothing, so in T02 and T03 the
    analyst saw no code: in T02 it guessed paths, which the rules dropped, and in T03 it gave no usable JSON. The
    model also listed a folder, and README notes raised `est_files` above the cheap path's 3.
  - After the fixes above (phrase terms, folders dropped, docs not counted, 4,000 output tokens): all 10 tasks, with
    one extra file in one run. One analysis call per task, 5 to 30 s, free on NIM.
  - Risk tags vary more than files. The analyst first tagged `public_api` on optional query parameters and
    `data_deletion` on a bugfix next to a DELETE; sharper definitions in the prompt removed those. The final run
    tags only T04 (auth, security, public_api: callers get new 401s) and T10 (migration: a new index).
  - The scoring script is not in the repository yet. A labelled set beyond these 10 tasks is still needed to tune
    the thresholds.
