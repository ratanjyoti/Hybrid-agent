# ADR 0043: An empty verification stage uses the detected commands

- Status: accepted
- Date: 2026-12-14
- Changes: plan 5.10 ("project settings; settings win"), plan FR-P5 (project settings page), plan 4.5 (the message of
  a validation error), `sandbox/detect.py`, `api/projects.py`, `core/errors.py`, the project settings page and
  `errorMessage()` in `lib/api/client.ts`.

## Context
The QA pass of 2026-12-14 (finding projects-import-1, confirmed by the verifier) found that saving the project settings
page, even only to rename the project, switched off every auto-detected check.
- The page says "Empty stages use what the agent detects", but it sent every stage, with `[]` for an empty box:
  `verify = {setup: [], build: [], lint: [], typecheck: [], test: [], test_narrow: null}`.
- The API stored that, and `merge_settings` read a present stage as an override, so `[]` won. `verify_config()` then
  had no setup, lint or test commands (`is_empty()` true), and every later session in the project ran no checks.
- The page did not show the detected commands at all (projects-import-5), so nothing told the user.
- Projects saved through the page before this fix have such an all-empty `verify` in their settings.

Nothing else relied on `[]` meaning "run nothing": no plan text, ADR or integration test, only the unit test that
encoded the bug (`test_detect.py`).

The same pass found that every validation error read only "The request is not valid" (projects-import-4,
ask-chat-04, pages-config-03), although the API knew which field was wrong.

## Decision
**One rule: a verification stage that is missing, null or empty in project settings uses what the agent detects**
(from `.agent/agent.yaml` or auto-detection, recorded at import as `verify_detected`). A stage with commands replaces
the detected ones, as plan 5.10 says.
- `merge_settings` overrides only stages that have commands. An override with no stage set and no `test_narrow`
  returns the detected config unchanged (source `detected`). This also repairs the stored all-empty overrides: they
  now change nothing, with no data migration.
- The API (`VerifyCommands`) accepts each stage as a list or null, default null. It trims commands, drops blank ones
  and rejects a NUL character. `PATCH /projects/{id}` stores only the stages that have commands; with none it removes
  `settings.verify`, so the project is back on the detected commands.
- The settings page sends only the stages the user filled. Each empty box shows the detected commands as its
  placeholder ("Nothing detected" for a stage with none), and the text above the boxes says that empty stages use
  them. When nothing at all was detected, it says that no checks run unless commands are added (plan 5.10).
- A stage cannot be switched off from project settings. To skip a detected stage, enter a command that does nothing
  (`true`), or set the stage to `[]` in `.agent/agent.yaml` before the import.

**Validation errors say what to fix.** The 422 body keeps its code `validation_error` and all problems in
`details.errors`. Its message is now the first problem, as "Field: message": the last named part of the location,
in sentence case ("Default branch", "Review sample rate", "URL"; a session message's field `text` reads "Message"),
and pydantic's text without its "Value error, " prefix. Example: "Name: String should have at most 200 characters". `errorMessage()` in the web app uses that
message, and builds the same text from the details when an older server sends only the generic one.

Project names are checked after trimming: a name of only spaces and a name with a control character (NUL included,
which PostgreSQL cannot store and which gave a 500) are a 422, on create, rename and zip upload.

## Alternatives
- **Keep `[]` as "run nothing" and repair only the all-empty case.** Rejected: an override saved with one box filled
  and the others empty would still switch the other stages off, and the page has no way to produce `[]` on purpose.
- **A per-stage "Off" switch that sends `[]`.** Not done: no one has asked for it, and it adds a control to every
  stage. It can be added later with an explicit field (for example `skip: ["lint"]`), so `[]` keeps one meaning.
- **A data migration that deletes the stored all-empty overrides.** Not needed: the read-side rule already ignores
  them, and the next save from the page removes them.
- **Build the readable message only in the web app.** Rejected as the only change: other API clients would still get
  the generic text. The web app does it too, as a fallback.

## Consequences
- Saving the settings page no longer changes which checks run, unless a stage's box was filled.
- Projects already saved with all-empty stages get their detected checks back at their next session, with no action.
  A project saved with some boxes filled keeps those stages and gets the detected commands for the others.
- An API client that sent `[]` to switch a stage off now gets the detected commands for that stage.
- Every 422 in the app (projects, sessions, routing, evals) now names the field and the problem in its message.

## Tests
- Unit `tests/unit/test_detect.py`: an empty or null stage keeps the detected commands; an all-empty stored override
  (what the page saved before) gives the detected config with source `detected`; `test_narrow` alone is an override.
- Unit `tests/unit/test_project_inputs.py`: a rename-only PATCH, with the page's new body and with its old all-empty
  body, leaves `verify_config()` unchanged and removes `settings.verify`; a filled stage is stored alone and wins;
  blank, control-character and too-long names give 422 "Name: ..." on create, rename and upload; a bad branch and
  21 build lines give a field message; `validation_message` labels.
- Web unit `tests/unit/project-settings.test.tsx`: detected commands as placeholders, a rename sends no empty stages,
  only filled stages are sent, the "nothing detected" text. `tests/unit/error-message.test.ts`: `errorMessage()`
  for the new message, the old generic one and FastAPI's own format.
