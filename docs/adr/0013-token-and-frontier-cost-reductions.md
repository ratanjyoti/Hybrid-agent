# ADR 0013: Token and frontier cost reductions

- Status: accepted (built and tested with the scripted models; the M9 evaluation set decides what stays)
- Date: 2026-12-11
- Proposal and evidence: `docs/lean-token-design.md` (sections 1 to 10)

## Context
The live runs of 2026-12-09 (116 NIM calls) showed where the tokens go:
- Executors used 90% of the input.
- 86% of a run's input was history sent again: every step re-sends the whole conversation, and compaction starts only
  at 70% of the window.
- Each run began with 3 to 5 reading steps.
- `todo_write` made up 20% of the tool calls.
- The reviewer spent 4,884 thinking tokens on an 18-token "approve".
- An escalated frontier loop took 22 steps and 87k tokens to redo the open model's work.

On the frontier side:
- Claude cached only the first two messages of the conversation.
- R5 (hard) tasks went straight into a frontier loop.
- Opus came first for planning and review.

## Decision
Phases A, B and C of the proposal, plus frontier levers F1 to F8. Each item below is a default that a setting can turn
off or tune.

### What goes into each call
| ID | Change | Where |
|---|---|---|
| C1 | **Task pack**: up to 4 files (250 lines each, 24k characters in all) are loaded by code: the planner's `files_hint` and the files the user mentioned, else the files that best match the task's code terms (`rg --count-matches --word-regexp`, secrets excluded). They are recorded as read, so they can be edited at once. The pack is **its own user message** after the task: masking hides it like an old tool result, and a fresh retry drops it, so it is not paid for on every step. No model call. | `agent/taskpack.py`, `runner.start_run`, `ToolRuntime.preload` |
| C2 | README fallback cut to 6k characters (about 1.5k tokens); AGENTS.md and CLAUDE.md keep 16k | `context.MAX_README_CHARS` |
| C3 | `read_file` default 400 lines (was 2,000); `search` default 50 results (was 200) | `tools/specs.py` |
| C4 | **Observation masking** (as SWE-agent and OpenHands do): before each request, tool results older than the newest 3 and longer than 400 characters become one line naming the tool, its argument and the first line. On endpoints that cache, this happens in batches of 10, so the cache breaks rarely; on endpoints that do not cache, at once. Planner runs are not masked. | `compaction.mask_old_results`, `executor_loop` |
| F1 | **Rolling cache breakpoint**: the newest message with text gets a third `cache: True` marker, set only on the copy that is sent. On Claude, every step then reads the earlier steps from the cache. Models that cache automatically drop the marker. | `context.with_rolling_cache` |

### How the loop runs
| ID | Change | Where |
|---|---|---|
| L1 | Executor prompt: start from FILES, the repo map, the HANDOFF and the ADVICE; read only what you need; `run_tests` with a target (the system runs the full checks after `finish`); keep a to-do list only for 4 or more steps; older outputs may be hidden | `prompts/executor.md` |
| L2 | `todo_write` only for tasks with `est_files` of 3 or more | `TaskBrief.todo`, `tool_names(todo=)` |
| L3 | **Fresh retry**: when a retry would continue a conversation over `fresh_retry_tokens` (12k), the run keeps parts 1 to 3 and gets one repair note: the check output, the earlier failed checks and the diff so far | `ActiveRun.restart`, `TaskRunner.repair_note` |
| L4 | **Token budget per run**: `Budget.max_input_tokens` (open 80k, frontier 150k, small 20k, planner 120k). The loop stops with BUDGET (E5), like the USD budget, which never triggers on free endpoints. | `registry/schema.py`, `routing.yaml`, `loop.py` |

### Which model does which job
| ID | Change | Where |
|---|---|---|
| M1 | The title comes from intake's summary; the title model runs only in chat and ask turns | `session_turn._turn`, `_save_title` |
| M2 | `role_limits.thinking: false` for intake, small, judge and `reviewer_lite`; it sends an endpoint's `no_thinking_params`, merged into its `extra_body`. The reviewer gets 2,000 output tokens and low reasoning. | `models.yaml`, `client.request_kwargs` |
| M3 | `planner_budget`: 15 steps, 1 attempt, USD 1, 120k input tokens. The planner writes `files_hint` and a "Context:" note per task. | `routing.yaml`, `router.budget_for`, `prompts/planner.md` |
| M4 | **Advisor**: an escalation from the open (or small) executor first gets one tool-free frontier call that reads the project context, the task, the task pack and the handoff, and returns `AdvisorAdvice` (diagnosis, steps, code hints, risks). A fresh open run follows it. A frontier executor run comes only if that fails, or if the advisor gives no answer. | `TaskRunner.advise`, `escalation.cheaper_first`, `prompts/advisor.md`, role `advisor` |
| M5 | Each endpoint can override `prompt_cache` (`explicit`, `auto`, `none`). `nim-minimax-m3.1-flash` is `none`: 249k input tokens, 0 cached. Masking uses the same setting. | `Endpoint.prompt_cache`, `schema.cache_mode` |

### Frontier levers
| ID | Change | Where |
|---|---|---|
| F2 | R5-hard uses `mode: advise_then_open`: the advisor writes the approach, the open executor works, and a **required** frontier review checks the diff. Without an advisor answer, the frontier executor works, as before. `frontier_only` keeps the frontier executor. **R2 (risky tags) stays on the frontier executor**: security and payments are where a cheaper model's mistakes cost most. | `routing.yaml`, `router.route`, `run_task` |
| F3 | Sonnet first for the planner and the reviewer; the new `planner_deep` role (Opus first) plans `new_project` and hard work | `models.yaml`, `session_turn._propose_plan` |
| F4 | The planner does not read the code in a long tool loop. It gets the repo map and the task pack (loaded by code), and has 15 steps and 120k tokens. The proposal's open-model repo brief was left out, because code does that job without a model call. | `planner_budget`, `runner.start_run` |
| F5 | E4, E5 and E6 from the open executor first get one fresh restart on the same role, with the handoff (`MAX_RESTARTS = 1`) | `escalation.cheaper_first` |
| F6 | The advised retry avoids the failed model's family (`minimax-*`, `kimi-*`…) when another family can serve the role (`lateral_before_frontier`) | `TaskRunner.same_family` |
| F7 | Frontier executors get a short extra prompt: `str_replace` for existing files, short narration, read only what you need. Output limit 8k per call (was 16k). | `prompts/executor_frontier.md`, `role_limits` |
| F8 | Sampled and large-diff reviews go to `reviewer_lite` (Kimi, GLM, then Haiku in hybrid; Sonnet and Haiku in frontier_only). Required and risky reviews stay on the frontier reviewer. | `TaskRunner.review`, `models.yaml` |

The order after a failure from the open executor is now:
1. Reflect.
2. Fresh restart (E4, E5, E6 only).
3. Advisor plus an open retry.
4. Frontier executor.
5. Stop or rescue.

Each step happens at most once per task, and each one appears in the session as an escalation note.

## Not built
- **F9** (routing limits tuned from results) needs pass rates per task kind from the M9 evaluation set and real
  sessions. Until those exist, moving the limits would be guessing.
- **F10** (a frontier spending guard per session) needs a new approval kind and its UI (plan section 7, with
  screenshots). It is a separate UI slice.
- **M5's automatic measurement** (the cache-hit share per endpoint from `llm_calls`, and a preference for endpoints that
  really cache) is not built. The `prompt_cache` override holds the measured fact by hand for now.
- **Budget editing in the UI**: `max_input_tokens` and `planner_budget` are set in `routing.yaml`; the routing card
  still shows only USD, steps and attempts.

## VERIFY before relying on it
1. **F1 on Anthropic.** The rolling marker often lands on a tool result. LiteLLM keeps `cache_control` on the text
   block inside the `tool_result`, and Anthropic documents tool results as cacheable blocks. This has not been checked
   live: there is no Anthropic key on this machine. Check `cache_read_input_tokens` on the second step of a Claude run.
2. **`no_thinking_params` per provider.** None are set yet, so `thinking: false` does nothing until an endpoint gets
   verified params. Nemotron on NIM already turns thinking off through its own `extra_body`
   (`chat_template_kwargs.enable_thinking: false`, verified 2026-12-09).
3. **Model family by key prefix** (`family()` = the registry key up to the first `-`). This holds for every key in
   `models.yaml` today; a new model key must follow the same pattern.

## Consequences
- Fewer tokens per step, from masking, the rolling cache and smaller reads. Fewer steps per run, from the pack and
  shorter prompts. Fewer frontier runs, from the advisor, the restart and the advised R5 path. Cheaper frontier calls,
  from Sonnet first and `reviewer_lite`.
- An escalated task can now take up to three open runs before the frontier executor. That costs time, but few dollars.
  `advisor: false` and `lateral_before_frontier: false` in `routing.yaml` switch the extra steps off.
- The model sees less of its own history. It is told that outputs may be hidden and can run a tool again. If the pass
  rate drops on the evaluation set, raise `mask_keep_results` or turn masking off for that role.
- New roles `planner_deep`, `reviewer_lite` and `advisor` appear in the models page, usage and escalation notes. The
  FakeModel maps `planner_deep` and `reviewer_lite` to the `planner` and `reviewer` scripts.
