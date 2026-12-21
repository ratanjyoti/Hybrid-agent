# ADR 0041: Short jobs get their own worker lane

- Status: accepted
- Date: 2026-12-14
- Changes: plan section 4.7 (job queue: claim order and concurrency), `app/jobs/queue.py`, `app/workers/main.py`,
  `app/core/settings.py` (`WORKER_SHORT_CONCURRENCY`), `.env.example`.

## Context
The QA pass of 2026-12-14 found that short jobs waited minutes behind agent turns (findings projects-import-2,
build-session-08 and the queue part of build-session-02).
- The worker ran `WORKER_CONCURRENCY` (2) identical slots. Each slot took the oldest queued job of any kind
  (plan 4.7: `ORDER BY created_at`).
- An agent turn (`run_session_turn`) runs for 5-30 minutes. With two turns running, both slots were held, and every
  other job waited until one of them ended. A turn queued before an import was also claimed first and then held the
  freed slot.
- Measured in the `jobs` table:
  - a template import (1 s of work) waited 620 s, a zip import 551 s;
  - the GitHub import of octocat/Hello-World showed "Importing..." for 185 s;
  - two `delete_project_volume` jobs waited 8 minutes;
  - a terminal command (`python --version`, 0.66 s) waited 367 s. Meanwhile the Terminal tab showed nothing, and a
    second command got `terminal_busy`.
- Over 24 hours the average wait was 119 s for `import_project` (max 620 s), 181 s for `terminal_command` (max 367 s)
  and 94 s for `delete_project_volume` (max 187 s).

## Decision
1. **Short kinds.** `queue.SHORT_KINDS` lists the kinds that finish in seconds: `import_project`,
   `delete_project_volume`, `cleanup_session`, `terminal_command` and `health_check`. The long kinds are
   `run_session_turn` and `run_eval`. A unit test fails when a new handler is added without being put in one of the
   two groups.
2. **Short lane.** The worker starts `WORKER_SHORT_CONCURRENCY` extra slots (default 1; 0 turns the lane off). They
   claim with `queue.claim_short`, the same `UPDATE ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1)` with
   `AND kind = ANY(:short)`, oldest first. They never take a turn or an evaluation, so the lane is free when a short
   job arrives.
3. **Main slots take short jobs first.** `queue.claim` still takes any kind, ordered
   `CASE WHEN kind = ANY(:short) THEN 0 ELSE 1 END, created_at, id`. When more short jobs arrive than the short lane
   runs, the next free main slot takes them before any turn.
4. **Stable order.** Jobs queued in one transaction share `created_at` (`now()` is the transaction's start time).
   The ULID `id` puts them in a fixed order.
5. **Unchanged:** `FOR UPDATE SKIP LOCKED`, `run_after` (retry backoff), attempts, heartbeats, the janitor, the
   interrupt at start-up and shutdown (all slots share the worker id) and the cancelling of queued jobs. At most
   `WORKER_CONCURRENCY` turns run at once, as before.
6. `job.start` and `job.end` log the slot's `lane` (`main` or `short`), and `worker.start` logs `short_concurrency`.

## Alternatives
- **Short jobs first, with no extra lane.** The simplest change, but a short job still waits until a running turn
  ends. In the QA case both slots were held by turns for more than 17 minutes. It is kept as point 3, but it is not
  enough on its own.
- **A higher `WORKER_CONCURRENCY`.** Rejected: it also lets more turns run at once. Each turn uses a sandbox of up to
  `SANDBOX_MEMORY` (4 GB) on an 8 GB host, and spends model money in parallel.
- **A separate worker service for short jobs.** Rejected: it needs a compose change and a second container with the
  Docker socket. An extra asyncio slot in the same process costs one database poll every 500 ms when idle.
- **Two short slots by default.** A terminal command may run up to `TERMINAL_TIMEOUT_S` (600 s), for example a dev
  server or a long install, and holds the one short slot meanwhile. The default stays at 1 to add as little parallel
  work as possible on the 8 GB host. The owner can set 2.
- **A `priority` column on `jobs`.** Not done: it needs a migration, and two classes of jobs are enough for now.

## Consequences
- An import, a volume delete, a session clean-up or a terminal command starts within one poll (0.5 s) when the short
  lane is free, even while every main slot runs a turn.
- Up to `WORKER_CONCURRENCY + WORKER_SHORT_CONCURRENCY` jobs run at once (3 by default, was 2). Short jobs are light
  for the worker: Docker API calls, one import container for a clone or an unzip, or one exec in the session's
  sandbox.
- A long terminal command holds the short lane. The next short job then waits for it to end (the user can Stop it)
  or for the next free main slot. If this happens often, set `WORKER_SHORT_CONCURRENCY=2`.
- Turns could wait if short jobs arrived without a pause. Short jobs are user actions that end in seconds, so this
  does not happen in practice.
- The claim's `ORDER BY` uses an expression, so Postgres sorts the queued rows instead of reading them in index
  order. `ix_jobs_status_run_after` limits the rows to the few queued ones, so the cost is not measurable.
- Not changed here (rest of build-session-02): the Terminal tab shows nothing while a command is queued, and Stop
  cannot cancel a queued command. Those parts are in `frontend/src/components/session/terminal-tab.tsx` and
  `app/api/workspace.py`. The wait itself is now short.

## Tests
- Unit `tests/unit/test_job_lanes.py`:
  - every handler kind is either short or one of the two long kinds;
  - the setting defaults to 1 and accepts 0;
  - with two main slots running turns, an import queued later is claimed by the short slot and runs while both
    turns still run; the short slot never takes a turn;
  - the worker starts the main and short slots, and none of the short ones when the setting is 0.
- Integration `tests/integration/test_job_lanes.py` (database only, the real claim SQL):
  - two turns are claimed by main slots, then an import is claimed at once by the short lane;
  - with two turns and an import queued, a main slot claims the import first, then the turns oldest first;
  - jobs queued in one transaction are claimed in `id` order;
  - the short lane keeps the retry backoff and skips finished jobs;
  - 12 claimers on both lanes over 40 mixed jobs claim each job once, and the short lane claims only short kinds.
