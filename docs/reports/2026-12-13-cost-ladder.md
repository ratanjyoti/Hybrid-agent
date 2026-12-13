# Cost report: the cost ladder (ADR 0028), 2026-12-13

## Answer
Yes, the cost has gone down a lot in the case that was costing money.

- **A small task whose free models are rate-limited or down** now costs **under 1 cent** on Claude Haiku. The old
  path cost about **$0.06–0.14**, through an Opus advisor call and then a Sonnet run. When no free model was up at all
  at the start, the old path **failed the task**.
- **A small task whose free models work** still costs **$0**. That case was already free.
- **Large, hard or risky tasks** keep Sonnet and Opus, which those tasks need. One waste is removed: an unreachable
  free model no longer pays for an Opus fix plan first.

## How a task is routed now
A task counts as small when it changes at most 3 files and is not hard, cross-module, risky or a new project. The
intake model estimates this for each request.

| Situation | Before | Now |
|---|---|---|
| Small task, free models work | free open model, $0 | the same, $0 |
| Small task, its free model is rate-limited or down mid-run | one switch to another free model, then an **Opus** fix plan (~$0.06) and a free retry, or a **Sonnet** run | one switch to another free model, then **Haiku** (~$0.004) |
| Small task, no free model up at the start | **the task failed** ("no model available") | **Haiku** does it |
| Small task, the free model keeps failing the checks | Opus fix plan, free retry, then Sonnet | **Haiku**, then Sonnet only if Haiku fails too |
| Larger task, free model unreachable | Opus fix plan, free retry, then Sonnet | **Sonnet** directly (the Opus fix plan is skipped) |
| Larger task, free model keeps failing | Opus fix plan, free retry, then Sonnet | unchanged |
| Hard (R5) or risky (R2) task | Opus plan or Sonnet, with a Sonnet review | unchanged |

Prices, in USD per 1M tokens:

| Model | Input | Cache read | Output |
|---|---|---|---|
| Haiku 5.5 | 0.10 | 0.01 | 0.50 |
| Sonnet 5.5 | 2.00 | 0.10 | 10.00 |
| Opus 5.5 | 4.00 | 0.20 | 20.00 |

Haiku costs 1/20 of Sonnet for the same tokens.

## Live measurements (real models, hybrid profile)
Both tests used the same small request on the humanize project: add `fraction_to_percent(numerator, denominator,
precision=1)`, export it, and add tests. Each task's budget was capped at $0.50.

| | Test A: free models as they were | Test B: every free NIM model parked |
|---|---|---|
| What happened | MiniMax was down and Kimi's NVIDIA queue was full (real outages), so after one switch Haiku took the task | No free model at the start (E9), so Haiku took the task |
| Models | intake: Nemotron Lightning (free); executor: **Haiku**; logic check and review: Nemotron Ultra and Kimi (free) | all on **Haiku**: intake, executor, logic check |
| Result | passed; correct function, exported; 754 project tests pass | passed; correct function, exported; 755 project tests pass |
| Time | 12 min (the free logic check waited in NVIDIA's queue) | 1.4 min |
| **Total cost** | **$0.0041** | **$0.0071** |
| Executor on Haiku vs the same tokens on Sonnet | $0.0038 vs $0.0655 (17×) | $0.0039 vs $0.0682 (18×) |
| The old path in the same situation | an Opus fix plan (~$0.06) and a free retry, then a Sonnet run (~$0.07) if that failed | the task failed |

The only real paid executor run in the database before this change was on Dec 12: a 2-file "add a percentage
function" task. Kimi was unreachable, so the old path sent it to **Sonnet for $0.137**, and the task still failed.
Its tokens at Haiku prices cost **$0.0072**. Under the new path, that task would have gone to Haiku first.

The Opus fix plan's cost (~$0.06) is an estimate: real advisor calls average about 8,000 input and 1,500 output
tokens, priced here at Opus rates.

## Tests run on the whole project
- **Backend unit tests:** 448 passed, 2 skipped. Ruff, format and mypy are clean.
- **Backend integration tests:** 106 passed, 0 failed, in 8 min 21 s. This includes 3 new cost-ladder scenarios:
  - open → Haiku → Sonnet;
  - a free model that is down → Haiku;
  - no free model at the start → Haiku.
- **Frontend:** lint and typecheck are clean, and 52 tests pass.
- **Live:** 2 sessions, both passed, $0.011 in total.

## Limits and what to watch
- **These are single runs.** NVIDIA's free models are up or down at different times of day, so how often Haiku is
  needed will vary. The Usage page shows Haiku under **Small**.
- **Haiku is weaker than Sonnet.** When Haiku cannot do a small task, both runs are paid. A Haiku run is capped at
  $0.15 and usually costs under $0.01.
- **The free logic check can be slow when NVIDIA is busy.** It added 10 minutes in Test A, at no cost.
- **Planning still uses Sonnet** for multi-step features in the hybrid profile. That is unchanged and is the
  largest remaining paid step for bigger requests.
- **Settings:**
  - `backend/config/routing.yaml` has `cheap_executor: true` and `cheap_max_files: 3`.
  - On the Models page, the routing card has a "Cheap executor" row where its model can be changed.
  - The `open_only` policy never uses a paid model.
