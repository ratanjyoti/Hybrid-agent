# ADR 0037: An empty reply is asked again once, then reported as an error

- Status: accepted
- Date: 2026-12-14
- Changes: plan section 5.5 (executor loop: a reply without tool calls ends the run), `agent/loop.py`.

## Context
The QA pass of the Vercel site (2026-12-14) found a General chat session, "Create Simple Ludo Game" (ask mode), that
showed **Done** with no reply under the user's message.
- `llm_calls`: MiniMax M3.1 Flash as `ask` used 8,061 reasoning tokens and 0 output tokens in 265 s. The `ask` role's
  limit is 8,000 output tokens (`role_limits` in `models.yaml`), so the whole limit went on hidden reasoning.
- The loop ended any reply without tool calls as `finished`, with the reply text as the summary. Ask and planner
  runs have no `finish` tool, so an empty reply ended the run as done, with an empty summary and no message.
- One-shot calls already had a fix for this (`reasoned_out` and `retry_budget` in `session_turn.py`, 2026-12-12).
  Agent-loop runs did not.

## Decision
In `executor_loop`, a reply with no text and no tool call:
1. **First time:** it is asked again.
   - The empty assistant turn is replaced by the placeholder `(no reply)`, followed by a short user note asking for
     the reply and short reasoning (`EMPTY_NOTE`).
   - The empty turn is replaced, not dropped. An assistant message with no content is not valid input for every
     provider, and dropping it would put two user messages in a row.
   - When the model reasoned (`usage.reasoning > 0`), the run's later calls get `max_tokens` 32,000. The client caps
     this at the model's own `max_output` (16,000 for MiniMax M3.1 Flash).
2. **Second time, in a run without `finish`** (ask, planner): the run ends as an error with code `empty_answer`, and
   an `error` event says what happened. The session shows the error card with Retry, not "Done".
   - If the model reasoned, the message says its output limit ran out while it was reasoning. Otherwise it says the
     model sent an empty reply twice.
   - The card's help line (`ERROR_HELP`) suggests asking for a smaller part.
3. **Second time, in an executor run:** unchanged. It gets the usual nudge (`Continue with tools, or call finish()`).

## Alternatives
- **Raise the `ask` role's limit for every call.** Rejected: most answers are short, and output costs 5x input on
  Claude. Asking again only when the limit was hit keeps the extra room for the calls that need it.
- **Move to the next `ask` model.** Rejected for now: the error event would already show before the next model's
  answer. More room fixed the observed case.

## Consequences
- An ask or planner run that loses its answer to reasoning makes one more call, with up to the model's own output
  limit. That is free on NIM. With Claude Haiku as the fallback, it costs at most about $0.01 (16k output tokens at
  $0.50 per million, `models.yaml`).
- No run ends as "done" with an empty answer any more.
- The planner path is safer too: an empty planner answer used to fail the JSON check twice. Now it is asked again,
  and if it is still empty the run ends as an error, which moves the planner on to its next model.

## Tests
- Unit `tests/unit/test_executor_loop.py`:
  - an ask run whose limit is below the reasoning it needs is asked again with 32k and answers;
  - an ask run that replies empty twice ends as `empty_answer` with one retryable `error` event;
  - an executor run that replies empty twice gets the retry note, then the nudge, then finishes.
