# ADR 0051: The done check counts only tests that pass after a change

- Status: accepted
- Date: 2026-12-22
- Changes: ADR 0031 (done check for the executor)

## Context
A live tester run on 2026-12-22 built a cron library (`cronsched`) through the app. Independent tests then found
real bugs: a crash, wrong day-of-week steps, accepted bad input, a slow search, and tests that fail in a clean copy.
The bug report went to the same session as a follow-up message.

The follow-up task ran on Gemini 3.5 Flash-Lite and was marked **passed** after 8 steps and 58 seconds. It had
changed no file:

- Step 1 read `cron.py`. Steps 2 and 3 ran the project's tests. They passed, because they did not cover the bugs.
- Steps 4 to 8 read files while the model wrote a long plan for the six fixes.
- The done check (ADR 0031) saw passing tests and no change for 6 steps, so it ended the run as finished.
- The verifier ran the same tests, which passed again. The logic check and the review both skip an empty diff.
- The task was marked passed. The session summary showed the model's unfinished plan, and every bug was still there.

The done check was built for a different case (live QA T08): the model had made the change, its tests passed, and
it kept checking by hand. Passing tests mean "done" only when they ran on the changed code. Passing tests before
any change only say what worked before the task.

The rule also blocked the note to start writing (ADR 0034). That note sits in the `elif` after the done check, so
once the early passing run set the done-check state, the note at step 8 could not come.

## Decision
- `executor_loop` remembers the worktree fingerprint when the loop starts.
- A passing test run counts for the done check only when the worktree then differs from that start fingerprint.
  Passing tests on the unchanged worktree clear the done-check state, as a failing run does.
- A new loop after feedback starts from its own fingerprint. The executor must change something after the feedback
  before its own passing tests count again.
- Nothing else changes: the note, the 3 + 3 steps, and ending a run stopped by the budget (E5) or the loop detector
  (E4) as finished all work as before, once a change has been made.
- An explicit `finish` with no change is still accepted. The note to start writing asks the model to call `finish`
  and say why when no change is needed.

## Consequences
- A run that tests first and then reads now gets the note to start writing at step 8, and keeps its step budget to
  make the change. If it never writes, the budget or the loop detector stops it and the task escalates, as for any
  run that makes no progress.
- A follow-up whose fix is not made cannot pass on the old tests through the done check any more.
- A task that truly needs no change, where the model only runs the tests and never calls `finish`, now runs until
  the write note and then the budget, instead of ending after 6 steps. This costs a few more steps on a rare case.
- Not covered here: the verifier, the logic check and the review still accept a task whose diff is empty when the
  model calls `finish` itself. A follow-up could ask the logic check to test the request against the code as it is
  when a bugfix or feature task changes nothing.
