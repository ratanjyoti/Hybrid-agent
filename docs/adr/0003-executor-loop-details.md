# ADR 0003: Executor loop details not fixed by the plan

- Status: accepted
- Date: 2026-12-08

## Context
M4 builds the tools, the executor loop, the message layout and the events (plan sections 4.6, 5.5-5.7, 14). A few
points are open or slightly at odds in the plan, and were decided while building.

## Decision
1. **Handoff in the task message, not the system prompt.** Appendix A.4 ends the executor prompt with
   `{handoff_section}`, but section 5.7 makes the system prompt cache breakpoint 1 and puts the handoff in part 3.
   The handoff goes into part 3; the executor prompt says to use a HANDOFF when the task message has one. The system
   prompt is then identical for every executor run of a role.
2. **`todo.updated` event** `{run_id, items}` for the `todo_write` tool. Section 5.6 says the tool "updates the visible
   checklist in the UI (event)" but section 4.6 lists no event for it.
3. **No-progress rule (E4).** "8 steps with no change in files or test results" would stop a model that is still
   reading new files at the start of a large task. A step also counts as progress when it makes a tool call not seen
   before in the run (new information). The repeat rule (same tool and arguments 3 times) counts only calls made since
   the last change in files or test results, so read-edit-read cycles do not trip it.
4. **Fake scripts.** The plan puts scripts in `backend/tests/fixtures/fake_scripts/` and picks them by a
   `[fake:<name>]` tag. Demo-mode scripts must ship with the app, so the app's scripts stay in
   `app/llm/fake_scripts/`; test scenarios live in `tests/fixtures/fake_scripts/`. Both the tag and a `match` regex
   work.
5. **Fake prices.** The fake models now have prices (copied from Opus 5.5, DeepSeek V4.1 Flash and GLM-5.3 Flash) as
   section 14 asks ("plausible fake prices, so the Usage page has data"). Nothing is paid; budgets apply in demo mode
   as they would live.
6. **Policy "ask" commands before M5.** Until approvals exist (M5), a command the policy marks "ask" is refused with
   a message to the model. The runtime takes an approval hook, which M5 connects to the approvals table.
7. **Compaction drops thinking blocks** from the kept messages, because a thinking block is only valid in the
   conversation that produced it.
8. **Run status.** `runs.status` is `completed` for finished and blocked runs, `cancelled` when stopped, `failed` for
   every other outcome; `runs.outcome` keeps the exact outcome (`loop`, `budget`, `context`, ...).

## Alternatives
- Keep `{handoff_section}` in the system prompt: every escalated run would start with a cache write of the whole
  prefix, which section 5.7 is designed to avoid.
- Strict "8 steps without file changes": simpler, but stops careful exploration.

## Consequences
- The frontend transcript reducer (M6) handles `todo.updated`.
- Escalation logic (M7) maps outcomes to triggers: `loop` -> E4, `budget` -> E5, `context` -> E6,
  `tool_errors` -> E7, `blocked` + `plan_conflict` -> E3, `budget_stop` -> Stop.
