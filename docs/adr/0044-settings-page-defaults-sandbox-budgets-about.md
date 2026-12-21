# ADR 0044: The Settings page gets the auto-approve default, Sandbox, Budgets and About

- Status: accepted
- Date: 2026-12-14
- Changes:
  - plan 7.4 Settings: the sections are built; Sandbox and Budgets are read-only (they stay in `.env`);
  - plan 4.5 API: `GET /settings` and `PUT /settings/session-defaults` (new);
  - plan 4.4 data model: one new row in the `settings` table, key `session_defaults`;
  - FR-L3: a new session takes its "auto-approve plans" value from that row;
  - `api/app_settings.py` (new), `api/sessions.py` (`create_session`), `main.py`, the Settings page.

## Context
The QA pass of 2026-12-12 (finding pages-config-05) found that the Settings page had only General (theme, default
mode, default policy), Providers and About. Plan 7.4 also asks for:
- General: "auto-approve plans";
- Sandbox: CPU, memory, network, idle timeout;
- Budgets;
- About: versions and links to docs.

The page comment said the editors "arrive with M8", but they never did, and no ADR deferred them. About still said
"Budgets, sandbox limits and routing are set in .env and backend/config/models.yaml", although routing has been edited
on the Models page since M8 (finding pages-config-15, part b).

"Auto-approve plans" existed only on each session (`sessions.auto_approve_plans`, FR-L3). The web app has no control
for it, so in practice only the evaluation runner turned it on.

## Decision
- **Auto-approve default, stored on the server.** A switch in General saves `{"auto_approve_plans": bool}` in the
  `settings` table under the key `session_defaults`. The `settings` table already holds the routing overrides and the
  provider keys, so no migration is needed. `create_session` copies the value into the new session. Sessions that
  already exist keep their own value; the default changes nothing that is running. A stored value that no longer fits
  the schema counts as off.
  - The default is off, as before.
  - It is stored on the server, not in the browser like default mode and policy, so a session started from any
    browser, or by an API call, gets the same behaviour.
- **`GET /api/v1/settings`** returns the default and a read-only view of what the server runs with:
  - `sandbox`: image, CPUs, memory, network default, idle timeout (`SANDBOX_*` in `.env`);
  - `budgets`: per task, per session, per month (`*_BUDGET_USD`), the month's spend, and the month start (UTC). The
    spend is the sum `budget_statuses` uses for the month check, so the page shows what the limit counts.
  - `about`: app version, Python version, database schema revision (Alembic), model mode.
- **`PUT /api/v1/settings/session-defaults`** `{auto_approve_plans}` saves the default (unknown fields are refused with
  422) and returns the same body as the GET.
- **Sandbox and Budgets stay read-only.** Each section says which `.env` names set them and that the server must be
  restarted. Budgets link to the Usage page; Sandbox says a project can turn its network off on its own settings page.
- **About** shows the versions, a link to the API reference (`/api/v1/docs`; through a proxy it needs sign-in, which
  the page's user has), and the repository docs (`README.md`, `docs/adr/`, `docs/progress.md`). The outdated `.env` note is removed.
  General says that routing is set on the Models page.

## Alternatives
- **Keep the default in the browser** (UI store, sent with the first message). Rejected: the composers, `MessageIn`
  and every client would have to send it, and a second browser would start sessions with a different behaviour.
- **Editable sandbox limits and budgets** (stored in the `settings` table, read by the worker and the budget check).
  Not done now: the worker and `llm/budget.py` read them from `Settings` (`.env`, cached per process), so both
  processes would need a reload path like the provider keys have (ADR 0021). Budgets are a safety limit on money;
  changing them from the web should get its own decision.
- **Show the git commit in About.** Not possible today: the images are built from `backend/` and `frontend/` without
  `.git`. A build argument could pass it in later.
- **An ADR that defers the sections.** Rejected: the data was already there, so showing it was cheap.

## Consequences
- With the switch on, a new session builds a plan without waiting for the owner, so model spend starts at once. The
  budgets above still stop the work. The switch text says that it applies to new sessions only.
- A session's own value can still only be changed through `PATCH /sessions/{id}`; the session screen has no control
  for it yet.
- The month spend on this page counts every model call this month, demo (`fake-*`) calls included, as the budget check
  does. The Usage page leaves demo calls out in live mode, so the two figures can differ after a demo run.
- The web app types these two routes by hand (`components/settings/use-app-settings.ts`) until `schema.d.ts` is
  generated again.

## Tests
- Unit `tests/unit/test_app_settings.py`: the stored default is read (missing, on, off, a value that no longer fits);
  the input refuses a missing or unknown field; both routes are in the OpenAPI schema.
- Integration `tests/integration/test_app_settings.py` (database only):
  - `GET /settings` returns the `.env` values, the month spend without last month's calls, and the versions;
  - turning the default on makes the next session auto-approve, an older session keeps its value, and turning it off
    again works;
  - a stored value that no longer fits reads as off; bad input is 422; without sign-in both routes are 401.
- Web unit `tests/unit/settings-page.test.tsx`: the five sections in order; sandbox limits in words; month spend and
  "Limit reached"; About versions and links, without the old note; the switch saves `{auto_approve_plans: true}`; a
  load error shows once, with "Try again" only for a network or server error; the save hook sends a JSON `PUT`.
