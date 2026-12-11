# ADR 0014: Planner context and budget

- Status: accepted (built and tested with the scripted models; the M9 evaluation set decides the thresholds)
- Date: 2026-12-11
- Changes: ADR 0013 C4 (planner runs were not masked) and L4 (the token budget counted every prompt token alike)

## Context
The planner is the most expensive role per call (Sonnet 5.5 first; Opus 5.5 as `planner_deep`). A planner run:
- starts with about 15k tokens: the system prompt and schema, AGENTS.md or the README, a 2k-token repo map, and up to
  4 files loaded by code;
- then reads in a tool loop of up to 15 steps. Every step sends the whole conversation again.

Three things made this costly:
1. Old tool results were never hidden in planner runs (`mask=job.kind != "planner"`), so every file read was sent again
   on each later step.
2. The repo map was the same for every request (`priority: []`): the planner had to search and read to find the right
   files.
3. The 120k-token run budget added up every prompt token, cache reads included. On a larger repo it ran out after about
   5 reads (estimate). The run then stopped with BUDGET, `planner_run` raised `planner_failed`, and the turn ended with
   no plan: everything read was wasted.

Only 3 planner runs are recorded live (MiniMax on small test repos, at most 1.7k tokens per prompt). No frontier
planner run has been measured, because there is no working frontier key yet.

## Decision
| ID | Change | Where |
|---|---|---|
| P1 | **Repo map focused on the request.** Before a planner run, code picks up to 20 files: the request's @mentions and named paths, then the best ripgrep matches for its code terms (the task pack's locator). The repo map lists them first, under the heading "Repo map (files that match the request first)". The planner's `repo_map` tool ranks them first too. The task pack reuses this search instead of running it again. | `taskpack.focus_files`, `context.ProjectContextCache.get(priority=...)`, `runner.start_run` |
| P2 | **Planner reads are hidden like the executor's**, but the planner keeps its newest 5 results whole (executors keep 3). Its prompt asks for short notes after each round of reading (paths, signatures, patterns, test names), because notes are never hidden. | `runner.PLANNER_KEEP_RESULTS`, `RunState.mask_keep`, `prompts/planner.md` |
| P3 | **Reads in one turn.** The planner prompt asks for all the reads and searches it needs in one turn. The loop already runs several tool calls per step, so 5 reads cost one round trip instead of 5. | `prompts/planner.md` |
| P4 | **A wrap-up note instead of a hard stop.** When a planner run reaches 70 % of its token or cost budget, or its last allowed step, a user message tells it to stop reading and answer. Tool calls after the note are not run: each gets a one-line "Not run" result. The run then has 3 more model calls: the answer, one stray tool call, and the schema repair turn. If it still gives no answer, it ends with BUDGET as before. Executor runs are unchanged: their BUDGET outcome drives E5. | `loop.WRAP_UP*`, `_near_budget`, `_budget_spent`, `RunState.wrap_up` |
| P5 | **Cache reads count at a tenth in the token budget** (`max_input_tokens`), for every run. A cache read costs about a tenth of fresh input at Anthropic, OpenAI and DeepSeek; endpoints without a cache report none, so free NIM runs are counted as before. | `loop.budget_tokens`, `CACHE_READ_WEIGHT` |

## Alternatives considered
- **An open-model scout that writes a repo brief for the planner.** It would move most of the reading to a cheap
  model. ADR 0013 (F4) chose code over a model call for this. Deferred: it needs a new role and evaluation data.
- **Outlines instead of whole files** (signatures without bodies) in the planner's reads. Deferred: it changes
  `fileops` and the read tool contract.
- **An open planner for small plans.** Deferred until the M9 evaluation can compare plan quality (that run costs money
  and needs the owner's approval).
- **Removing the tools from the wrap-up call.** Not every provider accepts a conversation that holds tool calls but no
  tool definitions. Answering stray calls with a stub works with every provider.
- **Embeddings or a vector index.** Not in Phase 1 (plan section 0, rule 11). Ripgrep and the repo map do this job.

## Consequences
- The planner's project-context message now depends on the request. Planner runs for different requests no longer
  share that cached message; they never shared it with executors, whose system prompt differs. Executor prefixes are
  unchanged and stay byte-stable.
- A planner run can go past its run budget by up to 3 calls after the wrap-up note. Task, session and month budgets
  still stop it at their limits.
- Runs on caching endpoints get more room under `max_input_tokens`. The USD budget still applies to paid runs.
- On caching endpoints, masking still waits for a batch of 10 hidden results (ADR 0013 C4). A short planner run on
  Claude may therefore never mask; P4 and P5 still apply.
- The notes cost a few output tokens per round of reading.
- 70 %, 3 calls, a keep of 5, 20 focus files and the 0.1 weight are starting values for the M9 evaluation to tune.
- Tests: `tests/unit/test_planner_budget.py`.
