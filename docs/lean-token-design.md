# Token and cost review: how the code spends tokens today, and the improved structure

Status: **built** (2026-12-11), recorded in `docs/adr/0013-token-and-frontier-cost-reductions.md`:
- Phases A, B and C (C1 to C4, L1 to L4, M1 to M5) and the frontier levers F1 to F8 are in the code. Each one is a
  setting in `routing.yaml` or `models.yaml`.
- Not built: F9 and F10, M5's automatic cache measurement, and budget editing in the UI. The ADR says why.
- Two things differ from this proposal: R2 (risky tags) stays on the frontier executor, and F4 uses the repo map and
  the task pack from code instead of an open-model repo brief.
- The numbers in section 7 are still estimates: the M9 evaluation set against real models decides what stays. Those
  runs cost money and need the owner's approval.

How this was made:
1. I read the code on the token path: `agent/loop.py`, `context.py`, `compaction.py`, `runner.py`,
   `orchestrator.py`, `session_turn.py`, `handoff.py`, `tools/specs.py`, the prompts, `llm/client.py`,
   `models.yaml` and `routing.yaml`.
2. I measured the real usage of every live call (116 calls, NVIDIA NIM, 2026-12-09) from the `llm_calls`, `runs` and
   `tool_calls` tables.

---

## 1. Summary

- **The agent loop spends 90% of the tokens.** Each step sends the whole conversation again (`loop.py` sends
  `state.messages` in full). Nothing in the history is ever shortened in practice: compaction starts only at 70% of
  the model's context window, about 90k to 280k tokens, and the longest real run reached 8k.
- **The model was never told what to save.** The executor prompt tells it to "read large windows" and keep a to-do
  list. It also tells it to run the tests itself, after which the system runs them again. `read_file` returns up to
  2,000 lines by default.
- **Work is thrown away twice.** The planner reads the code in its own 60-step loop, then each task reads it again.
  After an escalation, the strong model starts a fresh conversation and reads everything again.
- **Most of the fix is not new machinery.** It is better defaults, a task-specific start, a shorter history, and a
  different job for the strong model.

---

## 2. How the code spends tokens today, stage by stage

| # | Stage | What the code does now | Model calls | Measured | Problem |
|---|---|---|---|---|---|
| A | Session start | `session_turn._turn`: a title call (`_title`, small model) runs next to the intake call (`_intake`). The intake already writes a one-sentence `summary`. | 2 | intake: 493 input tokens and about 285 thinking tokens per call; title: 70 input | The title call duplicates the intake summary. Both models think before answering. |
| B | Plan | `planner_run`: a full tool loop (read-only tools) on the **frontier budget: 60 steps**, then a JSON plan. Tasks get `files_hint` (names only). | 1 loop | 15,682 thinking tokens against 6,015 of answers | Everything the planner reads is thrown away; each task reads the same files again. |
| C | Run start: the fixed part of the prompt | `context.build_messages`: system prompt + 11 tool definitions + project context (AGENTS.md / CLAUDE.md, **or the README**, up to 16,000 characters ≈ 4k tokens) + repo map (2k tokens, **not task-specific**: `priority: []`) + the task | 0 (built by code) | the first step costs 500 to 2,200 tokens | A long README is sent on **every step**. The map doesn't point at the task's files. |
| D | Work steps | `executor_loop`: each step sends **all** messages again. Tool results stay in full: `read_file` default 2,000 lines (cut to about 10,000 characters), `search` up to 200 matches, `bash` up to 6,000 characters, tests up to 6,000 characters. | 11 to 22 per run | per-step input 0.5k → 8.1k; one run: 59,530 tokens for an 8,126-token conversation | Cost grows with the square of the steps. Only 12% of tool calls are edits. Every run starts with 3 to 5 reads. |
| E | Checks | `verifier.run`: setup → build → lint → typecheck → test → acceptance, in the sandbox | 0 | free | Good. But the model has already run the same tests itself (prompt rule 4). |
| F | Retry | `run_task`: `active.append_user(feedback)` adds the error to **the same long conversation** | +steps | a retry starts on top of a 6k to 8k history | The retry pays for the whole history again. |
| G | Review | `orchestrator.review`: a frontier call on the diff, up to 4,000 output tokens, on risky tasks, large diffs and 10% of tasks at random | 1 | 4,884 thinking tokens for an 18-token "approve" | Thinking on a short yes/no answer. |
| H | Escalation | a new run: `start_run` builds a **new conversation**; the handoff goes in the task message; one small-model "approaches" call | 1 loop + 1 | the frontier loop: 22 steps, 87,251 tokens | The strong model re-reads and redoes the work in an expensive full loop. |
| I | Compaction | `compaction.compact` at 70% of `effective_window`; keeps the last 6 messages and summarises the middle | 1 | never triggered | Protects only against overflow, never against cost. |
| J | Budgets | `Budget`: max_steps, max_attempts, max_usd. The loop checks `cost_usd >= max_usd`. | — | NIM costs USD 0 | On free endpoints the cost budget never triggers; only the 40-step limit does. |
| K | Caching | `models.yaml`: every open model says `prompt_cache: auto` | — | MiniMax on NIM: 79 calls, 249k tokens, **0 cached**; Kimi on NIM: 38% cached | Caching depends on the endpoint, not the model. The registry assumes caching that isn't there. |

### Where the tokens actually go

| Who | Input tokens | Share |
|---|---:|---:|
| Agent loops (open + frontier executors) | 290,974 | 90% |
| Planner | 10,387 | 3% |
| Intake | 7,393 | 2% |
| Ask, reviewer, titles, handoff | 12,753 | 4% |

Tool calls in executor runs (116 in all):

| Kind | Tool calls | Share |
|---|---:|---:|
| Exploring (`read_file`, `list_dir`, `search`) | 32 | 28% |
| Commands (`bash`, `run_tests`) | 41 | 35% |
| To-do bookkeeping (`todo_write`) | 23 | 20% |
| **Edits** (`str_replace`, `write_file`) | **14** | **12%** |

---

## 3. What already works and stays

These parts are sound. The improvements build on them:

- **Checks are code, not model opinion.** The verifier ladder costs no tokens.
- **Handoffs are built by code** (`handoff.py`): diff up to 300 lines, error excerpt up to 3,000 characters, attempt
  history.
- **The prompt layout keeps a byte-stable prefix**: system, tools, project context, then the task. This is the right
  shape for endpoints that cache.
- **Command output is cleaned** (ADR 0010): escape codes, progress bars and repeated lines are removed.
- **The response cache** covers one-shot calls; **the session summary** covers follow-up turns.
- **Up to 6 tool calls run in parallel** per step (`MAX_PARALLEL = 6`), so several reads can share one step.
- **The routing rules**, the escalation ladder and the new progress-based decisions (ADR 0012).

---

## 4. The improved structure

The pipeline keeps its shape: understand → plan → route → work → check → decide → escalate. What changes is **what
goes into each call** and **which model does which job**.

```mermaid
flowchart TB
    subgraph S[Session start: 1 call]
      I[Intake, tiny model, thinking off<br/>also gives the title]
    end
    subgraph P[Plan: big requests only]
      PL[Planner, 20-step budget<br/>writes files_hint and key facts per task]
    end
    subgraph T[Each task]
      CP[Task pack, built by code<br/>files_hint contents + focused repo map]
      W[Open model works<br/>short history: old tool outputs hidden]
      C[Checks, built by code]
      D{Decide}
      R[Fresh retry<br/>new short chat: task + diff + error]
      A[Frontier ADVISOR<br/>1 call, no tools: fix plan]
      AP[Open model applies the plan]
      FX[Frontier executor, full loop<br/>only if the plan failed]
    end
    I --> PL --> CP
    I --> CP
    CP --> W --> C
    C -- pass --> OK[Commit, next task]
    C -- fail --> D
    D -- better --> R --> C
    D -- stuck --> A --> AP --> C
    AP -. still failing .-> FX --> C
    style D fill:#ffe600,stroke:#111,color:#111
    style A fill:#111,color:#fff
    style FX fill:#111,color:#fff
```

### Now versus improved, stage by stage

| # | Stage | Now | Improved |
|---|---|---|---|
| A | Session start | 2 calls (intake + title), both thinking | **1 call**: the title comes from the intake summary; thinking is off |
| B | Plan | 60-step frontier loop; its reading is lost | **20-step budget**; each task gets `files_hint` plus a short "facts found" note, so tasks don't re-read to rediscover them |
| C | Run start | general README (up to 4k tokens) + general repo map | instruction files in full, **README cut to about 1.5k tokens**; **task pack**: the contents of the `files_hint` files (about 6k tokens) + a repo map focused on those files |
| D | Work steps | the full history every step; 2,000-line reads; to-do lists; the model runs the full tests | **old tool outputs hidden** (the last 3 stay); **400-line reads**; no `todo_write` on small tasks; the model runs **narrowed** tests only |
| E | Checks | unchanged | unchanged |
| F | Retry | the error appended to the long conversation | **fresh retry** once the history passes about 12k tokens: a new short chat with the task, the current diff, the error core and the attempt history |
| G | Review | frontier, thinking, 4,000 output tokens | reasoning **low**, output limit about 1,500 |
| H | Escalation | full frontier loop from zero | **frontier advisor**: one call without tools, returns a fix plan; the open model applies it; the full frontier loop runs only if that fails |
| I | Compaction | at 70% of the window (never) | **hiding old outputs** (D) keeps history small; compaction stays as the overflow guard |
| J | Budgets | USD only | **plus a token budget per run** (input tokens) |
| K | Caching | assumed per model | **measured per endpoint** from `llm_calls`; executor roles prefer endpoints that really cache; history hiding uses that fact |

---

## 5. The changes, with code locations

Grouped by the three things that drive the bill.

### Group 1: what goes into each call (context)

| ID | Change | Code | Why (evidence) | Effort |
|---|---|---|---|---|
| C1 | **Task pack**: put the contents of the `files_hint` files (and files the user mentioned) into the task message, about 6k tokens in total. Build the repo map with `priority = files_hint`. | `context.task_message`, `runner.start_run` (it already passes `priority_files`) | every run started with 3 to 5 read steps | M |
| C2 | **Shorter README fallback**: AGENTS.md / CLAUDE.md stay up to 4k tokens; a README is cut to about 1.5k tokens | `context.MAX_INSTRUCTION_CHARS`, `build_project_context` | sent on every step of every run | S |
| C3 | **Smaller default reads**: `read_file` 2,000 → 400 lines; `search` 200 → 50 results | `tools/specs.py` (`ReadFileArgs`, `SearchArgs`) | every result stays in the history for the rest of the run | S |
| C4 | **Hide old tool outputs**: keep the last 3 tool results in full; replace older ones with one line, such as "read calc.py lines 1-120: hidden, read again if needed". On endpoints that cache, hide in batches (every 10 steps) so the cache breaks rarely. | new `compaction.mask_old_results`, called in `executor_loop` before each request | 86% of a run's input was repeated history | M |

### Group 2: how the loop runs

| ID | Change | Code | Why (evidence) | Effort |
|---|---|---|---|---|
| L1 | **Executor prompt**: "start from the files in the TASK, read only what you need"; "use `run_tests` with a target; the system runs the full checks after finish()"; to-do list only for 4 or more steps | `prompts/executor.md` | the prompt asked for large reads, to-do lists and full test runs | S |
| L2 | **No `todo_write` on small tasks** (`est_files` ≤ 2 or a plan task) | `tools/specs.tool_names`, `runner.start_run` | 20% of tool calls | S |
| L3 | **Fresh retry**: when a retry would continue a conversation over about 12k tokens, rebuild the messages as prefix + task + a repair note (diff, error core, attempt history) | `orchestrator.run_task` (the `append_user` branch); new `ActiveRun.restart()` | a retry pays for the whole history again | M |
| L4 | **Token budget per run**: `Budget.max_input_tokens` (open 80k, frontier 150k, small 20k); the loop stops with E5 like the USD budget | `registry/schema.py`, `routing.yaml`, `loop.py` (next to the `max_usd` check) | the USD budget never triggers on free endpoints | S |

### Group 3: which model does which job

| ID | Change | Code | Why (evidence) | Effort |
|---|---|---|---|---|
| M1 | **Title from intake**: when intake runs, use its `summary` as the title; call the title model only in chat or ask mode | `session_turn._turn`, `_title` | one call per session duplicates work | S |
| M2 | **Thinking off for tiny jobs** (intake, title, small, judge) through endpoint `params` where the provider supports it; reasoning low and output limit about 1,500 for the reviewer | `models.yaml` (endpoint `params`, `role_limits`) | 4,884 thinking tokens for "approve"; about 285 per intake | S, VERIFY per endpoint |
| M3 | **Planner budget 20 steps**, and the planner writes `files_hint` and a short "facts found" note per task | `router.budget_for`, `routing.yaml`, `prompts/planner.md` | 60 steps on the frontier budget; its reading is lost | S |
| M4 | **Frontier advisor**: on escalation, one tool-free call that reads the handoff plus the touched files and returns a fix plan or exact edits. A fresh open-model run applies it. The full frontier loop runs only if that fails. | `orchestrator.run_task` (escalation branch), `escalation.py`, new role `advisor` in `models.yaml` | the frontier loop re-did the work: 22 steps, 87k tokens | M to L, needs an ADR |
| M5 | **Caching measured per endpoint**: record each endpoint's cache-hit share from `llm_calls`; prefer endpoints that really cache for executor roles at equal price; C4 uses the same fact | `registry/schema.py` (endpoint `prompt_cache`), the health or usage job | MiniMax on NIM: 0% cached; Kimi on NIM: 38% | S to M |

S = small, M = medium, L = large.

---

## 6. Order of work

| Phase | Changes | Risk | What to measure |
|---|---|---|---|
| **A. Defaults and prompts** | C2, C3, L1, L2, L4, M1, M2, M3 | low: settings, limits and prompt text | thinking tokens, calls per session, tool calls and steps per run |
| **B. Shorter loops** | C1, C4, L3, M5 | medium: changes what the model sees | input tokens per run, steps per run, pass rate |
| **C. Strong model as advisor** | M4 | medium to high: changes the escalation ladder | frontier tokens per escalated task, how often the advice alone was enough, pass rate |

**Rule for keeping a change:** on the M9 evaluation set, it must lower **tokens per resolved task** without lowering
**the pass rate**. A saving that solves fewer tasks is rejected: failed tasks escalate and cost more in the end.

## 7. Expected effect (estimates; the evaluation set decides)

| Measure | Now (measured) | Target |
|---|---|---|
| Open-model run | 37k to 60k input tokens, 11 to 18 steps | about 20k to 30k, about 8 to 12 steps |
| Per-step input late in a run | grows to 6k to 8k | stays around 4k to 5k |
| A retry | continues a 6k to 8k history | starts at about 3k to 4k |
| Frontier tokens per escalated task | about 87k | about 5k to 8k when the advice works |
| Calls at session start | 2, both thinking | 1, not thinking |

These figures come from 6 real executor runs on small test projects. Real projects have larger files, so C1, C3 and C4
should matter more there, not less.

## 8. Trade-offs to watch

- **Hidden tool outputs (C4)**: the model may need something it read earlier. It can read it again: one step,
  cheaper than carrying it in every step.
- **Fresh retry (L3)**: loses the model's own reasoning. The error core and attempt history carry the important part.
- **The task pack (C1)** depends on the planner's `files_hint` being right. Search and read stay available.
- **The advisor (M4)** can be wrong. The full frontier loop is still there, so quality does not drop; that rare path
  costs one extra call.
- **Thinking off (M2)** could make intake labels worse. Compare labels before and after on the evaluation set.

## 9. Real systems these ideas come from

| Idea | Seen in |
|---|---|
| Hand the model the right files and a focused repo map at the start | Aider (repo map), Agentless (find the place first, then fix) |
| Hide old tool outputs instead of carrying them | SWE-agent (keeps only recent outputs in full), OpenHands (history condensers) |
| Strong model plans, cheap model edits | Aider's architect / editor mode |
| Cheap first, move up when the result is weak | FrugalGPT, RouteLLM (cascades); here the signal is real tests |
| Keep the prefix stable where the provider caches | Anthropic, OpenAI and DeepSeek prompt caching |

---

## 10. More savings aimed at the frontier model

Sections 5 to 7 already cut frontier use in four places: the advisor (M4), the planner budget (M3), low reasoning for
the reviewer (M2), and the shorter history (C4). These ten levers go further. They are ranked by expected effect.

Prices are from `models.yaml`, per million tokens:

| Model | Input | Cache read | Cache write | Output |
|---|---:|---:|---:|---:|
| Claude Sonnet 5.5 | $2.00 | $0.10 | $2.50 | $10.00 |
| Claude Opus 5.5 | $4.00 | $0.20 | $5.00 | $20.00 |

### F1. Cache the growing conversation on Claude (cost only; small change)
- **Now:** `context.build_messages` marks only two messages for caching (the system prompt with the tool
  definitions, and the project context). `client.prepare_messages` turns only those marks into `cache_control`. On
  Claude, the conversation after them is billed at the full input price on every step. GPT-5.5 caches the whole
  prefix automatically, so this applies to Claude only.
- **Change:** on every step, also mark the latest message, a "rolling" breakpoint (Claude allows four). Each step then
  reads all earlier steps from the cache, at 5% of the input price.
- **Effect, calculated** for the measured 22-step run (87,251 input tokens) at Sonnet prices: input cost falls from
  about $0.10 to about $0.02, **roughly 75 to 80% cheaper**. The token count stays the same; the bill shrinks.
- **Code:** `loop.py` marks the last message before each request; `prepare_messages` already does the rest.

### F2. The frontier model plans and reviews risky and hard tasks instead of doing them (largest change in tokens)
- **Now:** R2 (auth, payments, security…) and R5 (hard, more than 8 files, cross-module) send the task **straight into
  a full frontier loop**. That is the largest built-in source of frontier tokens.
- **Change:**
  1. One frontier advisor call writes the approach (the M4 advisor, used before the work instead of after a failure).
  2. The open model does the work.
  3. The checks run.
  4. A **required frontier review** of the diff follows.
- For the riskiest tags, a setting keeps the full frontier executor: `mode: frontier_executor` or `advise_then_open`
  per rule.
- **Why:** reading a 300-line diff costs a few thousand tokens. Running a loop costs tens of thousands.
- **Code:** `routing.yaml` (R2 and R5 get a mode), `orchestrator.run_task`.
- The evaluation set decides per rule whether quality holds.

### F3. A cheaper frontier model for each job
- **Now:** the reviewer and the planner use **Opus first**, twice Sonnet's price.
- **Change:**
  - Reviewer: Sonnet first. Checking a diff doesn't need the top model.
  - Planner: Sonnet for ordinary plans; Opus only for `new_project` or `hard`.
- **Effect:** about half the cost of those calls.
- **Code:** `models.yaml` role bindings; a routing rule for the planner.

### F4. The cheap model reads, the frontier planner only thinks
- **Now:** the planner reads the code itself, in a tool loop on frontier tokens.
- **Change:**
  1. Code and an open model build a short repo brief: entry points, key files, patterns and test layout.
  2. The frontier planner gets the brief and the repo map, and writes the plan in **one call**, with at most 5 tool
     steps if it must look something up.
- **Code:** `session_turn._propose_plan`, `planner_run`.

### F5. Escalate to the frontier only on signs that the cheap model can't do the task
- **Now:** E4 (going in circles), E5 (budget used up) and E6 (context too large) all escalate to the frontier
  executor. A budget or context problem is not proof that the task needs a stronger model.
- **Change:**
  - E5 and E6 first get one fresh restart on the open model, with the handoff.
  - E4 gets a fresh restart too.
  - E2 (stuck or worse), E8 (review blockers) and a second failure go to the frontier.
- **Code:** `escalation.escalate`.

### F6. A sideways step before going up
- **Change:** before the first frontier escalation on E2, one fresh try on an open model **from a different family**
  (for example MiniMax, then Kimi or DeepSeek), with the handoff. Models from different families tend to fail in
  different ways.
- Costs a few cheap tokens and may save a whole frontier run. Not used for risky tasks.
- The evaluation set decides whether it pays.

### F7. The frontier model writes less
- Output costs 5 times the input price on Claude.
- **Change:**
  - frontier runs edit existing files with `str_replace`, never by rewriting them with `write_file`;
  - the prompt asks for short narration;
  - the advisor returns edits as small search-and-replace blocks;
  - the frontier executor's output limit drops from 16k to 8k tokens per call.
- **Code:** `prompts/executor.md` (an extra block for the frontier role), `role_limits`.

### F8. Quality-control reviews on a cheaper model
- **Now:** the 10% random sample and the large-diff reviews also use the frontier reviewer.
- **Change:**
  - required and risky reviews stay on the frontier model;
  - sampled reviews go to a strong open model or to Haiku, at about 5% of the price.
- **Code:** `orchestrator.review` picks the role from `review_reason`.

### F9. Routing tuned from results, not guesses
- `routing.yaml` says its limits are starting guesses, for example "more than 8 files means hard".
- **Change:** once the evaluation set and real sessions show how often the open model passes each kind of task, move
  the limits. If the open model passes most "hard" tasks, R5 stops sending them straight to the frontier.
- **Code:** `routing.yaml`, with the numbers from M9.

### F10. A frontier spending guard per session
- **Change:** when a session's frontier spending passes a set amount (in tokens or USD), the next escalation asks the
  user first.
- The approvals feature already exists (`task_failed`, retry or stop), so this is a new approval kind.
- It prevents surprise bills, and the user sees why the strong model is needed.

### Order

| When | Levers | Why |
|---|---|---|
| With Phase A | F1, F3, F7, F8 | small changes: settings, prompt text and one cache marker |
| With Phase B | F5, F6, F10 | changes to the escalation rules |
| With Phase C | F2, F4, F9 | change who does what; need the M4 advisor and the evaluation numbers first |
