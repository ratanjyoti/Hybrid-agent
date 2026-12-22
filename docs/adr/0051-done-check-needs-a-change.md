# ADR 0051: The done check counts only tests that pass after a change

- Status: accepted
- Date: 2026-12-22
- Changes: ADR 0031 (done check for the executor)
- Amended: 2026-12-22, after two reviews (the baseline is the worktree when the task began, test artifacts aside)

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
- When a task's first run starts, the orchestrator records the worktree (`git status` against `HEAD`, with a content
  hash per file) as the task's baseline, and gives it to the tool runtime of every run of the task.
- A passing test run counts for the done check only when the worktree differs from that baseline
  (`ToolRuntime.has_changes`). Passing tests on a worktree with no change of the task's own clear the done-check
  state, as a failing run does.
- A change an earlier run or loop of the same task made counts: an escalation, a fresh retry or a feedback loop that
  keeps correct code can still finish through the done check.
- What an earlier task or turn left in the worktree does not count. A failed or stopped task leaves its edits there
  until the user undoes them, and the next message's task must not take them as its own change.
- Files a test run leaves behind are not a change: `__pycache__/`, `.pytest_cache/`, `.hypothesis/`, `.mypy_cache/`,
  `.ruff_cache/`, `htmlcov/`, `.nyc_output/`, `.tox/`, `.nox/`, `.benchmarks/`, `test-results/`,
  `playwright-report/`, `.coverage*`, `coverage.xml|json|lcov|out`, `cover.out`, `lcov.info`, `.testmondata`,
  `junit*.xml`, `*.pyc` and `*.py,cover`. Names a project may also use for its own files count as artifacts only when
  the file is new: report files (`.html`, `.css`, `.js`, `.json`, `.info`, `.xml`, ...) in a `coverage/` folder, and
  `report.xml`. So `app/coverage/rules.py` is still source.
- If the baseline cannot be read, the done check compares with the last checkpoint.
- Nothing else changes: the note, the 3 + 3 steps, and ending a run stopped by the budget (E5) or the loop detector
  (E4) as finished all work as before, once there is a change.
- An explicit `finish` with no change is still accepted. The note to start writing asks the model to call `finish`
  and say why when no change is needed.

History: the first version compared with the worktree at the start of each loop. A review found that a fresh retry
after feedback (same code, new loop) could then not finish through the done check. The second version compared with
the last checkpoint; the next review found that it took an earlier failed task's leftovers as this task's change.

## Consequences
- A run that tests first and then reads now gets the note to start writing at step 8, and keeps its step budget to
  make the change. If it never writes, the budget or the loop detector stops it and the task escalates, as for any
  run that makes no progress.
- A follow-up whose fix is not made cannot pass on the old tests through the done check any more.
- A task that truly needs no change, where the model only runs the tests and never calls `finish`, now runs until
  the write note and then the budget, instead of ending after 6 steps. This costs a few more steps on a rare case.
- When the agent commits its own work with `git commit`, its files no longer show in `git status`, so the done
  check does not see that change; the run ends on the model's `finish`, the write note or the budget.
- A task resumed after a worker restart, or run again by the user's Retry, takes its baseline again, so a change made
  before does not count for the done check. The model's own `finish` still ends the run.
- Not covered here: the verifier, the logic check and the review still accept a task whose diff is empty when the
  model calls `finish` itself. A follow-up could ask the logic check to test the request against the code as it is
  when a bugfix or feature task changes nothing.
