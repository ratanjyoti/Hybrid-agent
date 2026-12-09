# ADR 0008: Cost views, Models page, routing settings and General chat (M8)

- Status: accepted
- Date: 2026-12-09

## Context
Plan sections 7.4, 7.6 and 7.7 describe the Usage page, the Models page with its routing settings, the cost chip
and the budget dialog. They leave open where edited routing is stored, how the usage numbers reach the UI, and
how a provider that is out of credits is handled. The owner also asked for the app to work as a normal chat bot,
not only as a coding agent. Running against real models for the first time (NVIDIA NIM) showed two provider
behaviours that the plan does not cover.

## Decision
1. **Routing overrides live in the `settings` table** (key `routing`), as a strict `RoutingOverrides` model that
   stores only the differences from `models.yaml` and `routing.yaml`: profile, role bindings, defaults, confidential
   mode, trial endpoints and disabled endpoints. Each turn applies them in `SessionTurn._load` through
   `Registry.with_overrides` and `Router.with_overrides`, so a save takes effect on the next turn with no restart.
   A reset deletes the row. The config files stay the source of the defaults and are never written by the app.
   Unknown or fake models are rejected with `400 invalid_routing`.
2. **One usage endpoint returns every grouping.** `GET /usage` returns the KPIs and the spend by day (tier sums), by
   model, by role and by session (at most 500), all computed with SQL aggregates on `llm_calls` over UTC days. The
   Usage page and the cost popover call the same endpoint with different filters. Tests check the figures against
   direct SQL sums.
3. **General chat is a hidden project.** Each user gets one project of `settings.kind = "chat"` with a blank
   template. `POST /projects/chat` creates it, and `GET /projects` leaves it out. Its turns always go to the ask
   loop, whatever the mode. The ask and intake prompts cover general questions as well as code. This reuses
   sessions, history, streaming, costs and routing with no second data model.
4. **Out of credits is an endpoint failure, not a rate limit.** Provider errors that mean the account has no credits
   (`insufficient_quota`, `credit_balance`, and similar) are classified as `endpoint`, are not retried, and park the
   endpoint as unhealthy for 60 minutes with the reason "Out of credits". Routing then falls back to the next
   endpoint or model.
5. **Streamed text wins.** On NIM, LiteLLM's `stream_chunk_builder` returned the content twice. The final text is now
   built from the streamed pieces, and a mismatch is logged as `llm.stream_text_mismatch`.
6. **The small tier's chart colour is cyan-9** (`--chart-small`). Frontier is violet-9 and open is grass-9. Slate
   failed the palette validator's chroma floor. The three colours pass the validator in light and dark.
7. **`LLM_MODE` can be overridden from the shell.** Compose reads `LLM_MODE: ${LLM_MODE:-fake}`, so
   `scripts/dev.sh e2e` runs the api and worker in demo mode for the browser tests and then restores the `.env`
   mode. Automated tests never call paid models, even when the stack runs live.
8. **Budget dialog.** The dialog opens only for a `budget_reached` error that arrives after the page has loaded, never
   for one replayed from history. It names the budget, the spend and where to raise it. A component test covers it,
   because reaching a real budget in demo mode would take thousands of scripted calls.

## Consequences
- Routing can be changed from the UI without editing files. The files remain reviewable defaults.
- Usage figures come from one query layer, so the chip, the popover and the page cannot disagree.
- The General chat project is created on first use, which takes a few seconds once.
- An exhausted provider costs one failed call per hour instead of a retry storm.
