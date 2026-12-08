# ADR 0007: Orchestrator, plans and escalation (M7)

- Status: accepted
- Date: 2026-12-08

## Context
Plan sections 5.4-5.6 describe the planner, the per-task loop (route, execute, verify, review, reflect, escalate) and
the escalation triggers E1-E7. Building M7 raised points the plan leaves open: how plan tasks run as jobs, what a
stop looks like to the user, and how retries and replans are bounded so a task can never loop forever.

## Decision
1. **Plan tasks run inside the existing `run_session_turn` job.** Approving a plan enqueues a turn with `plan_id` in
   the payload; a retry from the task-failed card enqueues one with `retry_task_id`. The session's busy flag, Stop,
   the janitor and resume therefore work for plans with no new job kind.
2. **A stopped task asks the owner through an approval of kind `task_failed`** with three choices: retry (with the
   rescue model when one is configured), skip, stop. The approval carries the task, what was tried and why it
   stopped. A new user message expires a pending `task_failed` approval.
3. **Planner runs are quiet** (`stream_text=False`): their JSON never streams into the transcript; the plan card shows
   the parsed result. One repair turn is allowed when the JSON is invalid.
4. **The role picks the model, not the prompt.** A task routed to `small` (rule R3) still gets the executor prompt
   and tools.
5. **Bounds.** Escalation from an already escalated role (`frontier_executor`, `devops_executor`, `rescue`) stops
   instead of escalating again. E7 (tool errors) switches endpoint once, then escalates. E3 replans once per task.
   A reached budget (E5) is a stop. E1 reflect continues the same run with the check feedback appended, so the
   model keeps its context.
6. **Review sampling is deterministic per task** (`random.Random(task_id)`), so a rerun makes the same choice; tests
   set the sample rate to 0.
7. **Error signatures** are sha1 of stage, failing tests, top exception and first app frame (falling back to the
   normalised output tail), so "same error twice" (E2) ignores timings, paths and addresses.
8. **The verifier runs setup once per sandbox start** (marker file keyed by the setup commands and lock files), then
   build, lint, typecheck, test and the task's acceptance commands, stopping at the first failure. With nothing
   configured it records one skipped "none" stage.
9. **The executor brief always includes the user request** when the task description does not already contain it,
   so context (and the demo `[fake:...]` tag) survives replans.
10. **FakeModel role variants** `<role>@<task key>` (chosen from the `## TASK <key>` header) let one script answer
    each planned task; the reviewer answers "approve" by default. The demo script `plan_demo` drives the M7 e2e on a
    Blank project.
11. **Task API adds `model_name` and `model_tier`** (from the registry) so the Tasks tab shows display names without a
    separate models call; runs in the task detail carry `model_name` too.

## Alternatives
- A separate `run_plan` job kind: duplicates busy, stop and resume handling.
- Failing a task silently and moving on: hides spend and broken work; the plan wants the owner to decide.
- Random review sampling per attempt: flaky tests and different behaviour on resume.

## Consequences
- A plan with many tasks holds one job for its whole run; Stop and the janitor handle it like any long turn.
- The summary card for a plan says "N of M tasks passed" unless all passed.
