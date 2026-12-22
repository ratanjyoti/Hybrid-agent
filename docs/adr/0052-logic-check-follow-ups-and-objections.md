# ADR 0052: The logic check sees earlier requests and hears an objection

- Status: accepted
- Date: 2026-12-22
- Changes: ADR 0016 (logic check)

## Context
A live tester run on 2026-12-22 sent a bug report as a follow-up message in the session that had built a cron
library (`cronsched`). The first spec, in the session's first message, said: "day of week (0-7 or SUN-SAT, where 0
and 7 both mean Sunday)". The bug report said only that `a/step` in the day-of-week field runs up to 7 (Sunday).

What happened:

- The logic checker gets the current message as "the user request", plus the task's title and description. On a
  follow-up, that is the bug report alone. The executor's brief also has the earlier conversation; the checker's
  messages did not.
- The checker wrote "Assumption: the library uses 1-7 for day of week (Monday=1, Sunday=7)". From that it wrote a test
  that expects `MON,*/2` to give {1, 3, 5, 7}. Under the spec, `*/2` over 0-7 gives 0, 2, 4, 6, so the code's
  {0, 1, 2, 4, 6, 7} is right.
- The checker's second look confirmed the test as a violation. From then on, the confirmed case ran again on every
  attempt with no model call.
- Gemini 3.5 Flash-Lite, then Claude Haiku 5.5, then Claude Sonnet 5.5 got the failing test. Sonnet said: "Under your
  spec `*/2` in day-of-week is 0, 2, 4, 6 ... I did not change the code to match them." Nothing read that. The same
  test failed again, and the task failed and asked the user what to do.
- The code was correct: it passed all 676 independent tests (434 spec-only blind tests, 16 tests of the reported bugs,
  175 mutation-fuzz tests, 51 property and speed tests), and its own 16 tests in a clean copy.

## Decision
1. **Earlier requests.** At the start of a turn, `SessionTurn` loads the user's own earlier messages in the session:
   the 5 oldest (to find the first request, which usually holds the spec) and the newest 20. Slash commands and
   ask-mode questions are not requests and are left out. The assistant's replies are left out too: they describe the
   code, and the checker must not take "correct" from the code.
   - `earlier_requests_text` keeps the first request (cut at 4,000 characters), then the newest ones that fit (each cut
     at 2,900, 10,000 in all, so the newest two always fit), and marks a gap when requests in between are not shown.
   - The contract, hunt and confirm messages get them as `## EARLIER REQUESTS IN THIS SESSION`, after the user
     request. The contract prompt says a later request can change an earlier one; otherwise the earlier rules hold.
   - The review gets them too, as `## Earlier requests in this session`.
2. **An objection is heard.** `finish` has an optional `dispute` field: why a logic-check test the coding model was
   given contradicts the user's request, quoting the request. The feedback for a violation says when and how to use
   it.
   - When confirmed cases still fail and the run's `finish` has a dispute, the checker makes one more confirm call for
     the cases not yet heard in this run, with the objection (under `## THE DEVELOPER'S OBJECTION`, cut at 2,000
     characters) and the earlier requests. It judges the test against the user's words and what they clearly imply.
     Each case is heard once per run, so a case a later hunt confirms in the same run can still be objected to.
   - A case the answer does not judge (the call failed, or the answer left it out) was not heard: it stays, the
     feedback says so, and the run can object to it again. It is not remembered as kept.
   - A case it keeps comes back as a violation, with the checker's reason. The task remembers the reason. Until the
     next run, the feedback no longer offers another look (`HEARD_NOTE`). The progress rules treat the case as the
     same error, so the task escalates, and the next run can object once more.
   - When a later run objects to a case the checker kept before, the confirm call is told why it kept it, and the
     case is set aside only on `test_wrong` (not on `unclear`). A rejected objection cannot be worn down by asking
     again.
   - A case it no longer calls a violation is **set aside**: it leaves the confirmed cases, and the stage passes with
     the reasons. Cases keep their numbers across rounds, so the progress rules compare the same names.
3. **A set-aside case is evidence gone, so a review replaces it.**
   - For the rest of the task, every round in which the logic check finds no violation (it passes, has nothing to
     test, or cannot run) asks for a review (`mark_set_aside`). The reviewer gets the set-aside tests (code cut at
     1,500 characters), the checker's reasons and the objections.
   - That review runs on the frontier `reviewer` role. It avoids the model family of the run's model and of every model
     whose objection was upheld. The registry's `avoid` is a preference: when the role has no model of another
     family, the review still runs, and the task summary and the review stage say it ran on the coding model's own
     family. The default hybrid `reviewer` list now ends with GPT-5.5 and Kimi K3.1 Pro, so a Claude objection can
     leave Claude; `frontier_only` gets its own list without Kimi. If the review cannot run, the summary says
     `Not reviewed`.
   - Later hunts and confirm calls are told which tests were set aside and why. A hunt test with the signature of a
     set-aside case is dropped before it runs.
4. **Escalation carries the checker's words.** When the logic stage fails and the task escalates, the handoff to the
   next model has the checker's feedback, up to 8,000 characters. A longer text keeps its head and its last 2,000
   characters, because the end says why the tests were kept and how to object. A kept case escalates at once (same
   signature), so the note "already heard in this run" is swapped for the hint on how to object (`for_next_run`):
   the next model's objection will be heard. Before, the next tier saw only the test names.
5. **Assumptions are not evidence.** The confirm prompt says a test whose expectation rests only on one of the
   contract's assumptions is `unclear`, not a violation.
6. The FakeModel picks `checker@objection` for a confirm call that carries the objection. Without it, the call uses
   the `checker@confirm` steps. A single-turn call is always step 0, so the second look needs its own key.

## Consequences
- On follow-ups, the contract is written from the whole spec, not only from the latest message. Checker prompts grow by
  up to about 3,000 tokens on a follow-up. The checker runs on free NIM models in the hybrid profile.
- A wrong confirmed test no longer takes every model tier down with it. It costs one extra checker call when the
  coding model objects, and a frontier review on each later round of that task.
- A coding model could object to a real violation to get past it. Three things stand in the way: the checker decides,
  with the user's words in front of it; once it keeps a case, only `test_wrong` with a new reason sets it aside; and
  a reviewer from another model family then looks at the change with the set-aside test and the objection.
  If the checker wrongly agrees, later hunts will not write that test again, so the review is the last line for that
  case.
- Models-page routing overrides replace these lists. With the owner's saved one (open models first, Sonnet last), the
  review after a Claude objection goes to Gemini 3.5 Flash-Lite, a much weaker reviewer than Sonnet.
- User-facing text says "the coding model's objection". The prompt heading keeps "developer", the word the checker
  prompts use for whoever wrote the code.
- The finish tool's schema changed, so a cached tool prefix is rebuilt once.
