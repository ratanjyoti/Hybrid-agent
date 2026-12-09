# ADR 0010: Token optimisation and wasted-token accounting

- Status: accepted
- Date: 2026-12-09

## Context
The project has three goals: use fewer tokens, use open-weight models alongside frontier models, and pick and switch
models automatically. M3-M8 cover model choice, escalation and cost well. They do not cover the number of tokens
used. A cheaper model lowers the bill but not the token count. An open-model attempt that fails and is then
escalated spends tokens that the frontier run spends again. The "estimated frontier-only cost" (plan 5.11) prices
the hybrid's own tokens at Opus prices, so it cannot see that waste. The owner asked for the missing parts to be
built (2026-12-09).

Already in place, and not changed here:
- relevant files only: repo map, search and read tools
- tool output truncation
- compaction at 70 %
- a handoff built by code, with the diff capped at 300 lines
- prompt caching with a byte-stable prefix

## Decision
1. **Filter command output before truncating it** (`app/sandbox/output.py::clean_command_output`). The filter:
   - removes terminal escape codes
   - keeps only the last state of lines redrawn with carriage returns (progress bars)
   - collapses runs of identical lines
   - collapses runs of 4 or more lines that differ only in numbers, keeping the first and last
   - squeezes blank lines

   It applies to `bash` and `run_tests` results and to verifier excerpts. Error signatures still use the raw output.
   The `bash` result for the model is cut to the first 1,500 and last 4,500 characters (was 2,000 + 8,000; plan
   5.6). Errors sit at the end, so the tail keeps the larger share. Other tools keep the plan's limits.
2. **Token estimates use a tokenizer with a per-run correction factor** (`app/llm/tokens.py`).
   - Counting uses LiteLLM's bundled tokenizer: offline, about 0.2 s per MB, cached per message. It replaces
     characters / 4, which undercounted code by about 20 %.
   - After each call the run compares its estimate with the provider's reported prompt tokens and moves a factor
     (0.5 to 2.0) towards the ratio.
   - Compaction (5.7) and E6 decisions use the corrected estimate.
3. **Output limits per role** (`models.yaml: role_limits`).
   - `max_output_tokens` applies when a call sets no limit itself: 16k for executors and the planner, 8k for ask,
     32k for rescue.
   - `reasoning_effort` (low for intake, small and ask; medium for the frontier and devops executors; high for the
     planner and rescue) is sent only to models with `supports.reasoning_effort: true`: GPT-5.5 and Gemini 3.5
     Flash, which reason by default.
   - It is not sent to Claude: there the parameter switches extended thinking on, so leaving it out is the cheaper
     default.
   - An endpoint's own `params` still win.
4. **Exact-match response cache for one-shot calls** (`app/llm/response_cache.py`, Redis, `RESPONSE_CACHE_TTL_S`,
   default one day, 0 = off).
   - Only calls marked `cacheable`: intake, session titles, the handoff "approaches tried" summary and the session
     history summary.
   - Never agent steps, calls with tools, answers cut off at the limit, or demo-mode (fake) endpoints.
   - Evaluation runs build their own client without a cache, so repeats stay independent.
   - The key covers the chosen model, role, messages, tools and output limit. A hit is stored in `llm_calls` with
     status `cached`, zero tokens and zero cost.
5. **Running session summary for follow-up turns** (migration 0002: `sessions.history_summary`,
   `history_summary_until`).
   - Before, a turn carried the last 12 messages, each cut at 2,000 characters, and older ones were lost.
   - Now the last 6 messages stay verbatim. Once 6 older messages are waiting, the small model folds them into the
     session's summary (`prompts/history.md`, at most 300 words). Each message is folded once.
   - On failure the turn falls back to the old behaviour.
6. **Optional local open-weight model through Ollama** (`ollama-local` in `models.yaml`, `OLLAMA_API_BASE`).
   - Endpoints can read their base URL from an env var (`api_base_env`). Such an endpoint is skipped while the
     variable is empty and needs no key.
   - The model is bound last in the intake and small roles: local models that fit a laptop are not reliable
     executors.
   - `num_ctx` is set because Ollama's default context is a few thousand tokens.
   - Compose maps `host.docker.internal` to the host gateway, which Linux needs.
   - This saves money and keeps data private; it does not save tokens.
7. **Wasted tokens are measured** (`GET /usage` KPIs).
   - A call is wasted when its run was replaced: its id is an `escalations.from_run_id` (escalation, replan,
     switch or stop), or its task failed.
   - The API reports total tokens, tokens per resolved task (waste included), wasted tokens, wasted cost, wasted
     share and cached responses.
   - "Tokens per resolved task" for hybrid vs frontier-only on the evaluation set is the honest token comparison.
     The UI's frontier-only figure stays labelled an estimate.

## Not done, and why
- **Replacing out-of-date tool results inside a run** (for example a file read before it was edited): changing
  earlier messages breaks the prompt cache on every step. Reads of 90 % cached tokens cost less than the
  re-written prefix. Compaction already drops the middle of long runs.
- **Response caching for reviews and agent steps:** the input describes a sandbox state that changes, and a
  repeated review is usually a deliberate retry.
- **A separate early-stop rule for open models:** the loop detector (3 repeats, 8 steps without progress) and the
  run budgets (E4, E5) already end failing runs. The wasted-token figures will show whether tighter limits pay off.

## Consequences
- The executor sees shorter, cleaner command output. A failure printed only in the middle of a very long log can now
  fall in the omitted part. The model can re-run the command narrowed, or `grep` its output.
- The `reasoning_effort` values and Ollama's `num_ctx` are VERIFY items: LiteLLM 1.112 lists the parameters, but
  no live call has used them (the OpenAI key has no credits, and there is no Ollama server here).
- The Usage page does not show the new KPIs yet. The API returns them, so the UI can add them in a later change.
- One small-model call per 6 older messages in long sessions. It is usually free (NIM) or a fraction of a cent.
