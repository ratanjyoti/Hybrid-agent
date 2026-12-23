# ADR 0054: Claude on the public site, with its own small client and budgets that leave free sessions alone

- Status: accepted
- Date: 2026-12-23
- Changes ADR 0048 ("it must be free"): the public site may use Claude while the owner sets `ANTHROPIC_API_KEY`. Without
  the key it is the free Gemini site of ADR 0048.
- Changes plan 5.11: a used-up budget stops only work that can cost money; the model client refuses every paid call
  once a budget is used up.

## Context
Owner decision of 2026-12-23: Claude should be part of the public site, though every visitor's Claude call costs the
owner money, with hard limits on that cost.

- The site does without LiteLLM (245 MB of a 512 MB server, ADR 0048). Its own client (`app/llm/direct.py`) speaks the
  OpenAI chat format.
- Anthropic's OpenAI-compatible interface caches no prompts. The agent resends its whole conversation at every step, so
  without the cache a step costs about ten times as much.
- The official `anthropic` SDK (2.25.0) takes 70 MB and 1.2 s of CPU to load here: about 12 s on the site's tenth of a
  CPU. The site's peak was 276 MB without LiteLLM.
- Budgets (per task, session, visitor and month) are checked before every model call and stop it when used up, whatever
  the model costs. A visitor who used up their limit could then not go on even with the free models.

## Decision
**A third endpoint client, `anthropic`** (`app/llm/claude.py`): the Messages API through the official SDK, streamed.
- The history is converted from the OpenAI format: system messages to the top-level `system`; an assistant turn as its
  thinking blocks (unchanged), text and `tool_use` blocks; tool messages as `tool_result` blocks at the start of the
  next user message. It is made valid when another model wrote it: ids Anthropic refuses are rewritten, a call without a
  result gets an error result, a result without its call becomes text, empty messages are left out.
- The reply is converted back. Thinking blocks are kept for the next step (`keep_thinking_blocks`). When the model wrote
  its blocks in another order than thinking, text, calls (a thinking block between two calls), that order is kept in
  `block_order` on the message and sent back the same way: Claude 5.5 checks every thinking block against all that
  comes before it. Other clients and compaction drop the key.
- A refusal ends the turn as `content_filter` with nothing in it: no calls, and no half answer from before the refusal.
  The declined text has already been streamed: the loop replaces it on screen with a note.
  A call that the token limit cut off (the reply's last block) gets broken JSON, because the SDK fills a cut-off input
  in as a valid but partial object, and the agent would write half a file. A stream that ends without its last events
  is an error (502), for the same reason. A reply cut off while it was still thinking counts its tokens as reasoning,
  so the agent handles it as running out of room (ADR 0037): an executor or a one-shot call retries with more, a run
  that answers in text moves on to the role's next model.
- Usage adds every attempt of a server-side fallback (`usage.iterations`). Errors become the `DirectError` that the model
  client already reads (status, message, Retry-After); "prompt is too long" now counts as a context overflow, and the
  `error_code` of a spend limit (`enforced_spend_limit_reached`) as no credits, so the endpoint rests an hour.
- The SDK is loaded in a thread, at worker start when a Claude endpoint has its key (also one saved on the Settings
  page), or by the first call, which waits for it without holding the event loop. The certificates are read once.
- Endpoint `params` go into the request; `betas` among them sends it to the beta API with those headers.

**On the public site** (`models.free.yaml`): Claude Sonnet 5.5 is first for the frontier roles (plans, reviews, risky
tasks, advice, rescue, the deep logic check), Claude Haiku 5.5 for the cheap executor, and the Gemini models follow in
every list, so they take the calls while the key is not set. The open roles stay on Gemini. "Frontier only" adds Claude
to the open executor, light reviews, ask and checks; "Open only" lists the free models only.
- Sonnet: effort `medium` (Anthropic's advice for agentic coding; the default is `high`) and the server-side fallback
  to Sonnet 5 for "cyber" and "frontier_llm" refusals (beta `server-side-fallback-2026-07-01`, `fallbacks: default`).
- Effective context 120k for Sonnet (100k for Haiku, whose price rises above it): one step never resends more than about
  $0.25 of prompt.

**Budgets** (`app/llm/budget.py`), in two layers:
- `check_budgets` decides whether work goes on. A run's step is checked by the run's own model: it goes on when every
  endpoint of that model is free. A one-shot call (intake, review, advice, the logic check) is checked by the session's
  policy: it goes on when the policy reaches only free models (`Registry.profile_is_free`: no usable endpoint of the
  profile has a price). Otherwise the message says to choose "Open only" when that policy is free.
- `DbSpendGuard` is the hard limit. The model client asks it right before every attempt at a paid endpoint, retries
  included; it finds the
  call's run from `run_key` and raises `budget_reached` when a budget of that run's task, session, visitor or the month
  is used up. This holds whatever route led to the call: the first layer reads the session's saved policy, and a turn
  routes with the policy it started with, which an API call can change in the middle of the turn; the Models page can
  change; a free role's list can go on to a paid model (compaction). The executor loop treats the refusal as a budget
  stop. The guard is set when a worker starts (`set_spend_guard`), because each turn builds its own model client.
- A paid Claude call that breaks off after the stream began (Stop, a timeout, a cut connection) is billed by Anthropic,
  so the guard records what the stream had counted (`llm_calls.status = aborted`), at the price of the model that was
  answering. An error the API answered with is not billed and not recorded. Output tokens that had not been reported
  yet are not counted. The guard remembers who pays for each run it checked, so a call that breaks off because its
  session is being deleted is still charged to the owner (without the deleted links).
- A call that another model answered (Sonnet 5 after Sonnet 5.5's server-side fallback) is priced at that model's rates:
  `models.free.yaml` lists Sonnet 5 in no role, for its price. The whole call is priced so, the declined attempt too:
  a little more than the bill, never less.

Render's settings: `USER_MONTHLY_BUDGET_USD=0.50` a visitor, `MONTHLY_BUDGET_USD=10` for the site. The key is made in an
Anthropic Console workspace of its own, whose monthly spend limit (limits are per workspace, not per key) is the last
guard, outside the site.

**Sign-up notice**: `/status` says `claude_models` when a Claude endpoint has its key, and the notice visitors confirm
then also names Anthropic.

The local app is unchanged: its Claude endpoints still go through LiteLLM (the spend guard holds there too).

## Consequences
- Checked live on 2026-12-23 (about $0.015): Haiku and Sonnet made the tool call, answered after its result, read 3,323
  cached prompt tokens on the second call, and Sonnet took its own signed thinking block back. Sonnet accepted the
  effort and the fallback settings.
- The site's memory grows by about 70 MB while the key is set. Every paid call costs one more database read.
- Reviewed by four independent reviewers with adversarial verifiers. Fixed from the review: the one-shot calls' budget
  bypass (policy changed in the middle of a turn), unrecorded spend of broken-off calls, fallback calls priced too low,
  spend-limit errors treated as rate limits, reordered thinking blocks, half answers kept after a refusal, the SDK
  loaded on the event loop, a stream without its end taken as whole, thinking-only replies not retried, the sign-up
  notice and the deploy steps.
- An "Auto" or "Frontier only" session stops when its visitor's or the site's budget is used up; it does not move to
  the free models by itself. That needs the orchestrator and the session turn to choose models with the budget in
  mind; for now the message tells the visitor to choose "Open only".
- Prices and model ids come from Anthropic's model table (cached 2026-11-03) and `models.yaml` (2026-12-08). VERIFY them
  again before a change of the budgets.
