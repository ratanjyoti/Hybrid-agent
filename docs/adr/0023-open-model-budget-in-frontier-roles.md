# ADR 0023: An open model in a frontier role gets the open token budget

- Status: accepted
- Date: 2026-12-12

## Context
Live evaluation on 2026-12-12 (open_only profile, NVIDIA free tier). Task T02 was split by the planner into two
tasks; the planner tagged the second `public_api`, so rule R2 sent it to `frontier_executor`. In open_only that role
is an open model (Nemotron 3 Ultra; GLM-5.3 and DeepSeek V4.1 Flash had no key).

The run gets `frontier_budget`: 150,000 input tokens. That figure assumes a frontier model that caches its prompt;
cache reads count at their price weight (ADR 0014). NIM does not cache, so every step resent the whole conversation:
6.6k tokens at step 1, 14.4k at step 15. After 15 good steps (routes, tests and README edited, tests passing) the run
was stopped one step before it finished. The frontier executor is the last executor, so the task failed, although the
hidden tests passed.

ADR 0015 already raised `open_budget` to 240,000 input tokens for exactly this: uncached open models need about
6k tokens a step over about 40 steps. The open_only profile, and the hybrid profile without a frontier key, put open
models in frontier roles, but those runs kept the frontier token budget.

## Decision
When the model picked for an **executor** run is **open tier** and the run's `max_input_tokens` is below
`open_budget.max_input_tokens`, the run gets the open figure (`app/agent/runner.py::run_budget`). Steps, attempts and
the USD cap stay as routed, so a paid open endpoint is still bounded by `frontier_budget.max_usd`.

Not changed: frontier and small models, planner runs (their own budget and wrap-up, ADR 0014), and budgets already
larger than the open figure.

## Consequences
- An open model in a frontier role can work about as many steps as the open executor before the token budget stops it.
- On free endpoints the token budget is the only per-run limit (cost is USD 0), so a run can now use up to 240k input
  tokens of free quota instead of 150k.
- Test: `tests/unit/test_planner_budget.py::test_open_model_in_a_frontier_role_gets_the_open_token_budget`.
