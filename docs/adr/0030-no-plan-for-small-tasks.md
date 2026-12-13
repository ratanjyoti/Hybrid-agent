# ADR 0030: No plan for small tasks

- Status: accepted
- Date: 2026-12-13

## Context
A plan costs a planner run (Sonnet in the hybrid profile, Opus for new projects and hard work) and an approval click
before any work starts. The owner decided the planner stays on Sonnet (2026-12-13) and asked that small tasks skip
planning instead.

The intake can still ask for a plan for a small request. The repository-aware intake (ADR 0029) drops a plan in one
case only: a bugfix, quick edit or docs change of up to 2 files in one module. A small feature or refactor (for
example, one new function and its test) was still planned.

## Decision
- **A small task is never planned, whatever the intake said** (`session_turn.plan_skip_note`). It runs as one task.
  The rule adds a note to the intake's adjustments, and the log line `turn.plan_skipped` records it. It runs only
  while the intake still asks for a plan, so a plan that ADR 0029's rule already dropped is not noted twice.
- **"Small" means the same as for the cheap executor (ADR 0028,** `router.small_task`): at most `cheap_max_files`
  files (default 3), and not hard, cross-module, risky or a new project. One definition decides both the cheap model
  and the plan.
- **Plan mode, chosen by the user, still plans.**
- **The rule applies under every policy.** It saves a Sonnet plan in hybrid, an Opus plan in frontier_only, and a
  free-model plan's time in open_only.
- **Setting:** `skip_plan_small_tasks` in `routing.yaml` (default true).

## Consequences
- A small request no longer waits for a plan and an approval, and it costs no planner tokens. A plan measured from
  real runs (on Kimi) is about 19k input and 2.2k output tokens over 2 calls, or about $0.06 at Sonnet's list prices.
- Bigger work (more than 3 files, hard, cross-module, risky or a new project) is planned as before, on Sonnet.
- If the intake underestimates a change's size, the task runs without a plan. The executor's checks, the escalation
  ladder and E3 (replan on a plan conflict) still apply.
- The plan scenario `m7_plan` now uses a 6-file task. A new scenario, `m30_small_noplan`, checks that a small
  request asking for a plan runs as one task with no planner run.
