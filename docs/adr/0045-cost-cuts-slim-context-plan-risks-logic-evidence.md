# ADR 0045: Cost cuts: slim context on uncached endpoints, plan risk tags, partial logic-check evidence

- Status: accepted
- Date: 2026-12-15
- Changes: plan section 5.7 (message layout), 5.8 (plan tasks), ADR 0016 (logic check), `models.yaml`.

## Context
The owner asked for lower cost first and somewhat more speed second. Measured on live use since 2026-12-12
(`llm_calls`, `runs`, `tool_calls`, `verifications`):
- **Paid:** $0.22 in all. On 2026-12-15 the "code a scheduler" session paid $0.17 for two Sonnet runs. The planner
  had tagged task 2 (subprocess execution) `security`, and task 3 (the CLI of the new project) `public_api` and
  `security`. Rule R2-risky sends every such task to `frontier_executor` (Sonnet).
- **The planner's tags are not checked.** The intake analyst has precise tag definitions (ADR 0029), but the
  planner prompt only said "mark risk_tags honestly", and the plan's tags go straight to routing.
- **List price** (what the same tokens would cost on a paid host): $4.86 in all. The executor's input is the largest
  part: MiniMax 3.6M input tokens, Nemotron 3 Ultra 1.2M, Kimi 0.9M.
- **Caching by endpoint.** NIM caches nothing for MiniMax (0 of 3.7M input tokens) or Nemotron 3 Ultra (0 of 1.34M,
  not yet marked in the registry). Kimi on NIM caches 67%; Claude caches.
- **The fixed prefix.** An executor call starts at about 5.6k input tokens and grows only to 8-10k, because old tool
  results are masked. Every step resends the system prompt and tools (about 2k tokens), the project context (README
  up to 1.5k tokens, repo map up to 2k), and the task.
  - The first file change comes at step 6 on average, and 43% of steps come after it.
  - By then the README and the repo map have done their job.
- **Inconclusive logic checks.** 6 of 26 logic checks were inconclusive. In 4 of them the checker had put most
  requirements in one test file. One wrong expectation failed the whole file, so its passing tests were thrown away.
  An inconclusive check costs 2-5 minutes and then asks for a review.

## Decision
1. **Slim project context** (`context.slim_project_context`, `loop._slim_context`):
   - Applies to an executor run on an endpoint whose cache mode is `none` (`runner.wants_slim_context`). After its
     first file change, it sends part 2 of the prompt without the README and without the repo map, each replaced by
     a one-line pointer (`read_file`, `repo_map`, `search`).
   - AGENTS.md and CLAUDE.md, which are written for agents, stay, and so do the verification commands. They are
     recognised by the name found, so an AGENTS.md that is a symlink to another file stays too.
   - Endpoints that cache keep the whole context: a changed prefix would cost them a new cache write. The check is
     made on the endpoint that answered the step, since a run can move to another endpoint of its model (MiniMax
     and Nemotron 3 Ultra also have endpoints that cache).
   - Nothing changes when less than 400 characters would be saved.
   - Setting `slim_context_after_change` (default true). Log line `run.context_slimmed` with the tokens saved.
2. **Nemotron 3 Ultra on NIM is `prompt_cache: none`** (measured). Its runs therefore get the slim context and
   mask old results every step rather than in batches.
3. **Plan risk tags:**
   - `planner.md` gets the intake analyst's definitions. For example: security means code that guards a trust
     boundary, and running the user's own commands in their own tool is not; a plain CLI, a new endpoint or export,
     validation or error handling is not a risk by itself.
   - In code, a plan for a new project drops `public_api` (`plans.new_project_risks`), since nothing is published
     yet. "New" is asked of the repository, not of the message's intake label: a project made here from a template
     that still has fewer than 5 source files (the intake's "almost empty" threshold). So a revised plan of a new
     project is covered too. The scan runs only when a plan has a `public_api` task. R2-risky itself does not change: real auth, payment, migration and security work still goes to the
     frontier executor with a required review.
4. **Partial evidence in the logic check:**
   - A failed test file whose failure is not a confirmed violation (a wrong test, or an unclear requirement) still
     counts the tests in it that passed.
   - The check then passes, notes "N independent test file(s) passed in part" and lists the open questions,
     instead of ending inconclusive and asking for a review.
   - A file with several failing tests can get one judgement per test under its number; a violation for any of
     them is the file's verdict, so a `test_wrong` for another test cannot hide it.

## Not done, with the evidence
- **Thinking off for `reviewer_lite` on Nemotron 3 Ultra.** Free live probe, 12 calls with the real reviewer prompt
  and schema:
  - with thinking off, Ultra answered in 2-5 s instead of 13-26 s and caught the bug in 3 of 3 runs;
  - but it rejected the correct change in 2 of 3 runs, over invented problems;
  - a false rejection sends the executor round again, which costs far more than the review saves.

  Ultra's endpoint gets no `no_thinking_params`, and reviews keep reasoning.
- **Slimmer tool schemas.** They are already compact. A mechanical trim would save about 150 of 1,444 tokens per
  call, for some risk of provider quirks.
- **The executor's long reasoning.** 20 MiniMax calls over 60 s took 38% of its executor time; four of them reasoned
  9-12k tokens. NIM offers no reasoning control for MiniMax (LiteLLM refuses `reasoning_effort` for `nvidia_nim`,
  2026-12-12), and the same model retried reasons again (ADR 0037).

## Consequences
- An executor run on MiniMax or Nemotron 3 Ultra sends 0.4-3.5k fewer tokens on each step after its first change:
  about 5% of its input on a small repository, and about 15% on a project like humanize. The fewer tokens also make
  each of those steps slightly faster.
- A run that needs the map again after its first change calls `repo_map` (one step) instead of reading it on every
  step.
- Fewer plan tasks go to Sonnet because of a tag the task does not carry. The planner can still mark real risks.
- A logic check whose only file held one wrong test no longer costs a follow-up review.

## Open (owner decisions)
- **R2-risky goes to Sonnet** for real risk tags. The cheaper option: a free model executes, and the frontier
  reviewer's required review stays.
- **`planner` and `planner_deep` list Kimi first** (Models page override). Kimi is the slowest planner (median 152 s
  per call for `planner_deep`) and the most expensive per token at list price.
- **`lmstudio-local` comes first for intake and small** (Models page override). It is slower than Nemotron 3.5
  Lightning on NIM: 17 s against 2 s for a small call.
