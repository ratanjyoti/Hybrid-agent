# ADR 0037: An empty reply is not an answer

- Status: accepted (revised the same day after a live check, see "Revision")
- Date: 2026-12-14
- Changes: plan section 5.5 (executor loop: a reply without tool calls ends the run), plan 5.2 (next model of a
  role), `agent/loop.py`, `agent/session_turn.py`, `llm/client.py`.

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
A reply with no text and no tool call is never "done". In `executor_loop`:
1. **Ask or planner run (no `finish` tool) whose model reasoned** (`usage.reasoning > 0`): the run ends at once as an
   error with code `empty_answer` ("its output limit ran out while it was reasoning"). The loop emits no error event;
   the caller decides.
2. **Any other empty reply, the first time:** it is asked again.
   - The empty assistant turn is replaced by the placeholder `(no reply)`, followed by a short user note asking for
     the reply and short reasoning (`EMPTY_NOTE`).
   - The empty turn is replaced, not dropped. An assistant message with no content is not valid input for every
     provider, and dropping it would put two user messages in a row.
   - An executor run that reasoned gets `max_tokens` 32,000 for its later calls. The client caps this at the model's
     own `max_output`.
3. **Second empty reply, ask or planner run:** the run ends as an error with code `empty_answer` ("sent an empty reply
   twice"), again without an event.
4. **Second empty reply, executor run:** unchanged. It gets the usual nudge (`Continue with tools, or call finish()`).

The callers move on to the role's next model:
- **Ask** (`_ask`): up to 3 models (`ASK_MODEL_TRIES`). For each model that wrote no answer, the router picks the next
  `ask` model without it (`registry.select(..., exclude=...)`), and an `escalation` event with `action: "switch"`
  and `trigger: "empty_answer"` says which model failed and why. The session shows "Switched to {model}: {why}".
  Only when no other model is left does the session get the `error` card (`empty_answer`, retryable). Its help line
  (`ERROR_HELP`) suggests asking for a smaller part.
- **Planner** (`planner_run`): `empty_answer` now counts like `model_unavailable`, so the planner's next model (up to
  `PLANNER_MODEL_TRIES`) gets the job. If the last one fails, the planner's usual error path reports it.

The FakeModel now gets the same output limit a live call gets (`ModelClient.max_tokens`: the call's own, else the
role's, never above the model's). A scripted `reasoning: N` step therefore runs out of room exactly as a live model
does, so the tests cover the real path.

## Revision
The first version (same day) asked the **same** model again with up to 32,000 output tokens. A live check on the
Vercel site with the same request ("create a simple ludo game", General chat, ask) showed that this does not help:
MiniMax M3.1 Flash reasoned 8,077 tokens (264 s), then 16,133 tokens on the retry (681 s; 16,000 is its own limit),
and still wrote nothing. The session ended with the error card after 16 minutes. A model that reasons this long on a
request will most likely do it again, so the next model is a better second try than the same model with more room.

## Alternatives
- **Raise the `ask` role's limit for every call.** Rejected: most answers are short, output costs 5x input on Claude,
  and the live check shows that more room alone did not produce an answer.
- **Same model again with more room** (the first version). Replaced, see "Revision". It is kept for executor runs,
  where the run's work so far would be lost by a model change.
- **Lower the reasoning effort for `ask`.** Not done here: `reasoning_effort` is not supported by every endpoint, and
  it would weaken answers that need reasoning. It can be set per role in `role_limits` if needed.

## Consequences
- No run ends as "done" with an empty answer any more.
- An ask answer lost to reasoning costs one extra call on the next model instead of a long retry on the same one. In
  the live case that is about 4 minutes less waiting. The next model is the router's choice for `ask` in the
  session's profile, so its price follows the owner's routing (free on NIM; Claude Haiku at about $0.004 for an 8k
  answer, `models.yaml`).
- The session shows which model was skipped and why, so the owner can change the `ask` binding if one model keeps
  failing.

## Tests
- Unit `tests/unit/test_executor_loop.py`:
  - an ask run whose answer is lost to reasoning ends at once as `empty_answer`, with no error event and no retry;
  - an ask run that replies empty twice ends as `empty_answer`, with the retry note in between;
  - an executor run that replies empty twice gets the retry note, then the nudge, then finishes;
  - an executor run that reasoned out gets 32k on its retry.
- Integration `tests/integration/test_session_flow.py` (script `turn_ask_reasoned.yaml`):
  - ask bound to fake-small then fake-open: fake-small reasons out, the session shows the switch and fake-open's answer;
  - ask bound to fake-small only: the session ends failed with one retryable `empty_answer` error.
