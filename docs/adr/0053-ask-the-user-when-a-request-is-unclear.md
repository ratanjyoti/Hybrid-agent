# ADR 0053: The agent asks when a request is unclear

- Status: accepted
- Date: 2026-12-23
- Changes: ADR 0029 (intake), plan section 5.6 (`ask_user`)

## Context
The owner asked how the system handles a vague request such as "make the app faster", and then asked to "enable human
clarification" instead of guessing.

What happened before this decision:

- **Nobody asked.** The intake classified the request, the router picked a model, and the coding model decided alone
  what "faster" meant.
- **Assumptions came too late.** The logic checker (ADR 0016) listed its assumptions, and a test that rested only on an
  assumption could not fail the task (ADR 0052). But the summary showed "Assumed: ..." only after the work was paid
  for.
- **The `ask_user` tool was built but never turned on.** Plan 5.6 specifies it, and the tool runtime implements it.
  No caller passed `ask_user=True` or set the hook, so a model that tried to ask got "not available".
- **The frontend would not have let you answer.** It counts `waiting_approval` as busy and holds a new message until
  the status changes.

## Decision
1. **The intake says how clear the request is.** `IntakeTriage`, `IntakeAnalysis` and `IntakeResult` get two fields:
   - `clarity`: `clear`, `assumed` (details left open that the code and the project's conventions settle) or `unclear`
     (the request does not say what to change or what success means, and two reasonable readings lead to different
     code).
   - `questions`: at most 3 short questions, only when `unclear`.

   The analysis, which read the code, wins over the triage. Its questions can name what it found ("the orders list
   or search?").
2. **Ask before any work: rules in code** (`agent/clarify.py`, `questions_to_ask`). Questions go to the user only when
   all of these hold:
   - Someone is there to answer. A session with "auto-approve plans" on is hands-off: evaluation runs, and users who
     chose not to be asked. It never asks.
   - The request is not already an answer to the agent's questions. The agent asks once per request.
   - The mode is build or plan.
   - The intake type is not `question`.
   - The intake says `unclear` and gives at least one question.
   - The task is not small (ADR 0028's test). A small task is cheap to redo, so the agent states its assumption
     instead of asking.
3. **The turn stops before it spends.**
   - The turn writes an approval of kind `clarify` with `{questions, message_id, summary}` and emits
     `approval.requested`.
   - It ends as `waiting_approval`, with the reason "The agent has a question about your request".
   - No planner, executor, checker or reviewer runs. The cost is the intake calls only.
4. **Your next build or plan message is the answer.** You can type it in the card's box or in the message box.
   - The turn finds the pending `clarify` approval and makes one request out of the original request, the questions
     and your answer. It saves that request on your message (`content.request`), so a Resume runs the same request.
   - It marks the approval `allowed` with the answer and runs the intake again. The intake never asks a second time.
   - Your answer is now part of the request, so the logic check's contract and the review take it as your own words,
     not as an assumption.
   - "Let the agent decide" sends a message that says so.
   - Ask-mode messages and slash commands leave the question open. Stop expires it.
5. **The coding model can ask during the work.**
   - `ask_user` is offered to executor runs (open, frontier, devops, cheap, rescue) when someone is there to answer.
   - The model may ask one question per task. A second call gets "decide yourself" with no new approval.
   - The question is an approval of kind `question` with `{question, task_id}`. The run waits for it the way a command
     approval waits.
   - `POST /approvals/{id}` takes an `answer`. Allow needs a non-empty answer. Deny means "let the agent decide".
   - The tool result is the answer, or "decide yourself and say what you assumed". When you stop the session, the run
     ends.
   - An answer is added to the turn's request, so the logic check and the review see it.
6. **Waiting does not count against the task's time limit.** The 30-minute limit (ADR 0012) now leaves out the time
   the run waited for you. This covers command approvals as well as questions.
7. **The question card.**
   - It shows the questions, an answer box, "Send answer" and "Let the agent decide".
   - The answer box takes focus when the session waits for you.
   - While a `clarify` question waits, the message box works normally: it is not busy.
   - After the decision, the card shows the answer, "Left to the agent", or "Expired".
   - The `ask_user` tool call itself is not shown as a step: the card already shows the question.

## Alternatives
- **Ask from the logic checker, after the work.** This is too late: the money is spent, and the code already rests
  on a guess.
- **Answer a `clarify` question through `POST /approvals/{id}`, which would create the message.** This would copy
  the message endpoint's rules: idempotency, one turn at a time, the turn quota and the mode. Sending a normal message
  reuses all of them.
- **A separate setting, "Ask me when the request is unclear".** "Auto-approve plans" already says "do not stop for
  me", and evaluation runs set it. A separate setting can come later, if owners want plans approved automatically but
  still want to be asked questions.
- **Ask on every unclear request, small ones too.** This interrupts more often for work that costs cents to redo.

## Consequences
- A vague, non-small request costs only the intake calls until you answer.
- A hands-off session behaves as before.
- An evaluation run is unchanged, because it sets auto-approve.
- The FakeModel's default intake analysis copies the first look's `clarity` and `questions`, so a scripted triage
  decides.
- The coding model's tool list now holds `ask_user` in interactive sessions. Its tool definitions differ between
  hands-off and interactive sessions. They stay byte-stable within a session, so the cache prefix is unaffected.
- Your answer to a mid-run question is not saved as a message. It lives in the approval and the transcript, and a
  later follow-up turn does not see it in its history.
