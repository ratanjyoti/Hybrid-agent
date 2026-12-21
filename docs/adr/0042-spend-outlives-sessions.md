# ADR 0042: Model calls outlive their session; evaluation pages fixes

- Status: accepted
- Date: 2026-12-14
- Changes:
  - plan 4.4: "every child table has `ON DELETE CASCADE`" no longer holds for `llm_calls`;
  - plan 7.4 Evals and plan 15 (statistics): the per-profile 95 % CI is a Wilson interval; the dataset is a text field;
  - `db/models.py`, migration `0003_llm_calls_outlive_sessions`, `api/usage.py`, `api/evals.py`, `evals/estimate.py`,
    `evals/stats.py`, `evals/report.py`, `evals/run.py`, the Evals pages.

## Context
The QA pass of 2026-12-14 (area pages-config) found:
- **pages-config-01 (major).** Deleting a session or a project deleted its model calls. Plan 4.4 puts
  `ON DELETE CASCADE` on every child table, and `llm_calls.run_id` and `llm_calls.session_id` followed it
  (sessions -> runs -> llm_calls, and sessions -> llm_calls; projects -> sessions in turn). After a delete:
  - the Usage page lost the calls (the live line went from 209 to 207 calls within one refresh);
  - the monthly budget (`budget.py`, a sum over `llm_calls` this month) went down. Deleting sessions therefore made
    room for more spending, although the money had been spent.
- **pages-config-08.** Runs started from the CLI stored the requested `--limit`, not the number of tasks the dataset
  had. A finished run over 3 tasks showed "Done 3 / 10".
- **pages-config-09.** A run whose job died with the worker showed "Failed", "waiting" in every cell, and no reason.
  The reason was only on the job row (`last_error`: "worker restarted", "no heartbeat").
- **pages-config-10, -11.** The New run dialog said "Estimating..." for good when no profile was ticked. It also
  clamped Tasks and Repeats for the request but kept the typed value (999) in the field.
- **pages-config-12.** "estimated $0.97 (Hybrid $0.96)": the total was rounded up to cents, the parts to the nearest
  cent.
- **pages-config-14.** Plan 7.4 asks for a dataset column, a dataset choice and "resolve rate with 95 % CI". None was
  there.

## Decision
**Spend is kept.**
- `llm_calls.run_id` and `llm_calls.session_id` are foreign keys with `ON DELETE SET NULL` (`_fk_keep` in
  `models.py`). `run_id` may now be empty. `project_id` already had no foreign key, so it keeps the deleted project's id.
- Migration `0003_llm_calls_outlive_sessions` changes only the two constraints and the column's NOT NULL. Existing
  rows keep their values. Its downgrade restores CASCADE and deletes the rows whose run is gone, as the old cascade
  would have.
- Every other path into `llm_calls` goes through runs or sessions: `projects -> sessions -> runs`, and
  `tasks -> runs` (`runs.task_id`). All of these now end in SET NULL. Other child tables still cascade (plan 4.4).
- Usage: the efficiency query joins `runs` with an outer join, so a call whose run is gone still counts in tokens.
  Totals, days, models and roles read `llm_calls` alone. The by-session table lists existing sessions only: a deleted
  session's calls have no session to link to.
- The monthly budget needs no change: it sums `llm_calls` and now keeps counting deleted sessions' calls.

**Evaluations.**
- The CLI stores `limit = len(tasks)`, as the API does. For runs stored before this fix, a finished run (done or
  cancelled) reports as its task count the number of distinct tasks in its results. Every item of a finished run
  leaves a row (done, error or skipped), so that count is the real one.
- A failed run with no `summary.error` gets one when it is read: "The run stopped before it finished: the worker
  restarted while it was going. Start a new run to try again." The text comes from the job's `last_error`. In the
  matrix, a finished run's missing items say "Not run". "waiting" is kept for active runs.
- Each profile's estimate is rounded up to cents, and the total is the sum of these figures. It is still never below
  the exact figure.
- `ProfileMetrics.resolve_rate_ci` is a 95 % Wilson score interval. It is in the run summary, in the metrics table
  (row "Resolve rate, 95 % CI") and in the report. Runs summarised earlier show "-".
- The runs table has a Dataset column. The New run dialog has a Dataset field (a folder under `evals/`, default
  `evals/tasks`). It is applied when the field is left, and the task count follows it.
- With no profile ticked, the estimate box says "Pick at least one profile to see the estimate." Tasks and Repeats
  out of range are marked invalid, with "Use 1 to N". Start is off until they are fixed, and when the field is left it
  shows the value that will be used.

## Alternatives
- **A separate spend ledger** (a monthly total or per-day table, updated on every call), keeping CASCADE. That would
  mean two sources of truth for spend, and the Usage page's days, models and roles would still lose the calls.
  Rejected.
- **Soft-delete sessions and projects.** That would change every list, search and the volume clean-up. It is too wide
  for this bug.
- **Drop the foreign keys** (as `project_id`). The ids would stay, and the by-session table could show "Deleted
  session", but nothing would check the links any more. SET NULL keeps the check, and the totals are what matter.
- **Bootstrap CI for one profile's rate** (plan 15 uses the bootstrap for the comparisons). With few tasks and 100 %
  resolved, every resample gives 100 %, so the interval would be a point. Wilson is the usual choice for one rate
  with small samples.
- **A dataset list** (`GET /evals/datasets`, a select). This needs a new endpoint and a new generated client type.
  Phase 1 has one dataset (plan 15), so a text field checked against the existing `GET /evals/tasks?dataset=` is
  enough for now.

## Consequences
- Deleting a session or project no longer lowers Usage totals or the monthly budget. `llm_calls` now only grows;
  nothing trims it yet.
- Tasks of a deleted session are still deleted. So after a delete, "cost per resolved task" can go up: the spend stays
  and the resolved tasks go.
- The by-session rows may add up to less than the total spend.
- The live database needs `alembic upgrade head`. The api container runs it when it starts.
- Estimates can be up to one cent per profile higher than before.

## Tests
- Integration `tests/integration/test_spend_outlives_sessions.py` (database only):
  - deleting a session through the API leaves the month's budget spend, the Usage totals, tokens, days, models and
    roles unchanged, and the rows lose only their run and session;
  - the same for deleting a project;
  - the migration on a database that already has calls: downgrade, write calls, upgrade. The rows stay, and the
    delete rules are SET NULL.
- Integration `tests/integration/test_evals_api_qa.py`: a run lost with the worker says why (detail and list); the
  runner's own error is kept; a finished CLI run with `limit 10` over 2 tasks reports 2 tasks and "4 / 4"; the
  estimate is the sum of its parts.
- Unit `tests/unit/test_llm_calls_keep_rows.py` (the model's delete rules, and one migration head) and
  `tests/unit/test_eval_qa_fixes.py` (Wilson values, metrics and report with and without the CI, estimate rounding,
  failure text, task count, and the CLI storing `len(tasks)`).
- Web unit `tests/unit/evals-qa.test.tsx`: no profile, out-of-range fields, the dataset field, "Not run" and the reason
  on a failed run, "waiting" while running, the CI row, and the Dataset column.
