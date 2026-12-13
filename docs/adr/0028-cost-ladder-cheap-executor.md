# ADR 0028: Cost ladder: free open models, then Claude Haiku for small tasks, then Sonnet

- Status: accepted
- Date: 2026-12-13

## Context
The owner asked to lower the cost of a task. When open models hit a rate limit or an error, a cheap Claude model
should take small tasks, and costlier models should run only when they are needed. Very small tasks should cost
very little.

The hybrid ladder before this decision (ADR 0013) had three steps:
- An open model failed the checks, looped, ran out of budget, or could not be reached.
- Then came one fresh restart, then one advisor call on **Opus** and a second open run.
- Then a whole **Sonnet** run.

Three cases were costly or broken:
- **A small task's open models were unreachable.** NIM rate limits, a full queue ("router queue max_wait_ms"), and
  DEGRADED hosts were all seen live on 2026-12-13. After one E7 switch the task went to the Opus advisor or straight to
  Sonnet. The only real Claude spend in the database, $0.137 on Sonnet, came from this chain on a 2-file task.
- **No open model was usable when a task started** (all parked, or no NVIDIA key). The task failed at once with "No
  model is available for the open_executor role". This happened even when a Claude key was set.
- **An E7 escalation still asked the Opus advisor for a fix plan.** A fix plan does not help a model that cannot be
  reached or that sends broken tool calls.

Prices (`models.yaml`, VERIFY 2026-12-08), USD per 1M tokens:

| Model | Input | Cache read | Output |
|---|---|---|---|
| Haiku 5.5 | 0.10 | 0.01 | 0.50 |
| Sonnet 5.5 | 2.00 | 0.10 | 10.00 |
| Opus 5.5 | 4.00 | 0.20 | 20.00 |

Haiku costs a twentieth of Sonnet per token.

## Decision
1. **A new role, `cheap_executor`**, sits between the open and the frontier executor.
   - Hybrid binds it to Claude Haiku 5.5.
   - open_only binds it to free models only, and skips the step anyway.
   - It uses the executor prompt, the executor tools, and the frugal block of the paid executors.
   - Its budget is the open run budget (40 steps, 240k input tokens, $0.15).
2. **A small task** is one with at most `cheap_max_files` files (default 3). It must also not be hard, cross-module,
   risky or a new project. The step applies only under the hybrid policy (`router.cheap_step`): open_only never pays,
   and frontier_only does not use the open executor. Both settings are in `routing.yaml` (`cheap_executor`,
   `cheap_max_files`).
3. **The ladder for a small task** (`escalation.cheaper_first`):
   - Free open models first. E7 switches to another open model once.
   - A loop, a used-up budget or a full context gets one fresh restart on the same model (unchanged).
   - Then the cheap executor, with the handoff. There is no Opus advisor call: the cheap run does the work for less
     than the advisor's plan.
   - The frontier executor runs only when the cheap run fails too.
4. **E7 skips the advisor for every task size.** An unreachable model, or one sending broken tool calls, goes to
   the cheap executor (small task) or to the frontier executor (other tasks). Other escalations of larger tasks keep
   ADR 0013's restart → advisor → frontier ladder.
5. **No usable model for a role** (`escalation.when_no_model`). The task no longer fails when it can go up the
   ladder:
   - **E9:** no open model is reachable when a task starts. A small task goes to the cheap executor, any other task
     to the frontier executor.
   - **E7:** a switch found no other open model. The task goes to the cheap executor if it has not been tried,
     otherwise to the frontier executor.
   - **The cheap model is missing** (no Anthropic key, or Haiku is down). The task goes to the frontier executor.
6. The paid-executor prompt block now says "You run on a paid model". Before, it said the stronger model, which is
   not true of Haiku.

## Consequences
- **Very small tasks cost about nothing.** Intake, executor, checks, logic check and sampled review all try free
  models first.
- **A small task whose free models are rate-limited** is done on Haiku for cents instead of Sonnet for dimes. Before,
  if no free model was up at the start, the task failed.
- **Haiku is weaker than Sonnet.** A small task Haiku cannot do now pays for a Haiku run and then the Sonnet run. That
  Haiku run is capped at $0.15, and with the prompt cache it usually costs about $0.01.
- **Haiku spend appears under "Small" on the Usage page**, because Haiku's tier is small.
- **Fake-model scenarios** that pin the old frontier path now use medium tasks (5 files). New scenarios cover:
  - open → cheap → frontier;
  - an open model that is down → cheap;
  - no open model at the start → cheap.
