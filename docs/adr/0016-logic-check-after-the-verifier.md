# ADR 0016: A logic check after the verifier

- Status: accepted (built and tested with the scripted model; not yet measured with real models)
- Date: 2026-12-11
- Changes: plan section 5.5 (`run_task`: verify, then review) and 5.10 (the verifier ladder); adds the roles
  `checker` and `checker_deep`

## Context
Today a task passes when the verifier ladder passes (setup, build, lint, typecheck, the project's tests, acceptance)
and, for some tasks, a model reviews the diff. That shows nothing broke and that the agent's own tests pass. It does
not show the change does what the user asked:
- The agent writes its own tests, so a misunderstanding passes its own tests.
- The review is a model's opinion and covers about 10 % of ordinary tasks.

The owner proposed a stronger check: write down what must be true (a contract), let an independent model look for a
concrete case that breaks it, run that case, and act only on evidence.

## Decision
After the ladder passes and before the review, the task gets a logic check (`agent/logic_check.py`).

1. **Contract.** The `checker` model turns the user's request, the task and any plan acceptance items into numbered
   requirements, plus the assumptions it had to make. It gets the request only, never the code, so the code cannot
   shape what "correct" means. It is written once per task (kept across retries and escalations, reset on a replan).
   `testable: false` (docs, config, styling) ends the check.
2. **Hunt.** The checker gets the contract, the diff, the results of the checks that passed, how a single test file
   runs in this project, and the head of one existing test. It writes up to 3 test files aimed at cases that could
   break a requirement. It is asked to "find a case that breaks the requirements", not "is this correct?". Where an
   invariant fits, it writes property-based tests: Hypothesis is installed in the sandbox when missing (Python), and
   fast-check is used when the project already has it (JavaScript).
3. **Run.** The backend writes each file into the project with a name that cannot clash with a project file, runs it
   alone with the project's own runner (`test_narrow`, or pytest/unittest from the test command), and removes it.
   The files never reach a checkpoint. A file that does not load or finds no tests is no evidence either way.
4. **Second look.** Files that failed go back to the checker once, with their output: `violation`, `test_wrong` or
   `unclear`. Only a `violation` counts.

| Result | Action |
| --- | --- |
| At least one valid test ran, none broke a requirement | passed: review rules as before, then checkpoint |
| Confirmed violation | the failing test and its output go to the executor; the progress rules (ADR 0012) decide reflect or escalate, as for a failing test |
| Test wrong, or requirement unclear | the test is set aside; unclear ones are listed as open questions in the task summary |
| Nothing could be tested (no runner, no valid test, no answer) | a review is required (`on_insufficient: review`) |

Later rounds first re-run the confirmed cases, with no model call. With `max_hunts: 1` (default), the task passes when
they pass. A confirmed case that still fails has the same signature, so the escalation rules see a repeated failure.

**Which tasks.** `mode: auto` checks feature, bugfix and new_project tasks, and any task with risk tags, when the diff
changes a source file that is not a test. `always` and `off` are the other modes (`routing.yaml`,
`defaults.logic_check`).

**Which model.** `checker` uses open models of several families, and `checker_deep` (frontier) is used for risky tasks
and required reviews. The executor's own model family is left out when another one is available, so the model does not
check itself. In `open_only` both roles are open models.

**Cost.** Two short calls per checked task (contract and hunt; the contract is cacheable), plus a third only when a
test fails. The tests themselves run in the sandbox for free. A task the rules do not select costs nothing.

**Time limits.** Each checker call has a whole-call limit (`UTILITY_TIMEOUT_S`): contract 240 s, hunt 480 s, second look
180 s. When a call runs out, its endpoint is parked and the next checker model gets the call. Without these limits, a
host that streams a few tokens at a time never trips the 120 s idle limit. In the first live run, one Kimi call on NIM
kept a task waiting for 23 minutes.

## Consequences
- A logical error that the project's tests and the agent's own tests miss can now be found, and it comes back to the
  executor as a failing test, not as an opinion.
- The check still depends on a model: a wrong contract or a weak hunt finds nothing. The second look can call a real
  bug "test wrong". The evaluation harness (hidden tests, false-pass rate) is what measures how much the check helps.
- Assumptions are recorded in the task summary, not confirmed by the user. Asking the user first would need a new
  approval kind.
- Projects whose tests cannot run one file at a time (other languages, node without `test_narrow`) get a required review
  instead. That costs one review call per checked task.
- Installing Hypothesis changes the sandbox's Python environment, not the project's files.
- Demo mode and tests: without a script, the FakeModel's checker says "nothing to test", so existing flows are
  unchanged apart from one extra contract call per checked task.
- Not done:
  - a live measurement (false-pass rate and cost with and without the check), which needs the owner's approval;
  - asking the user to confirm assumptions;
  - fast-check installed when missing;
  - the stronger grading for the evaluation harness (re-running the repo's own tests, deliberately wrong solutions,
    grading the agent's own tests).
