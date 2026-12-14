# ADR 0033: The janitor spares the jobs its own worker runs, and a job someone else ended is dropped

- Status: accepted
- Date: 2026-12-14
- Changes: plan section 4.7 (job queue: heartbeat and janitor), `app/jobs/queue.py`, `app/workers/main.py`.

## Context
On 2026-12-14 the live check of ADR 0032 ran the percentage task on the humanize project. The PC went to sleep at
12:08 IST and woke at 13:08 (Windows Kernel-Power events 42 and 107). The containers were frozen along with it.

What happened after the wake:
- **07:38:43Z.** The worker's janitor runs every 30 s and woke before the job's own heartbeat (every 20 s). The wall
  clock had jumped an hour, so the job's last beat looked 60 minutes old. The janitor marked the job interrupted, and
  the session too. The job was still running in that same process.
- **07:40:43 to 07:44:41Z.** Nothing told the job's coroutine. The turn went on: model calls and tool calls (search,
  read_file, bash). Its heartbeat no longer matched a row (`status = 'running'` was false) and failed silently.
- **07:42:53Z.** The session showed "interrupted", so it was resumed. The new turn closed the old run in the database
  ("The worker restarted during this run") and started its own. **Two turns now worked on one session and one worktree**
  at once, each with its own model calls. Stop ended both, because both listened for the same Redis key.

The only thing that stops a running turn is the Stop key. The janitor changes rows, not coroutines. The same thing
happens after any pause longer than 2 minutes: host sleep, a VM pause, or an event loop blocked for that long.

## Decision
1. **The janitor never interrupts a job its own process is running.** The worker keeps the set of job IDs whose
   handler runs now (`_LIVE_JOBS`, added when the handler starts and removed when it ends). `interrupt_stale(...,
   keep=...)` leaves those out. They are alive by definition, so a sleep no longer ends the turn: after the wake the
   heartbeat catches up and the run goes on.
2. **A heartbeat that finds its job no longer running drops the job.** `queue.heartbeat` returns whether it updated a
   running row. When it did not (the janitor of another worker ended the job), the worker cancels the handler, as a
   worker shutdown does: the run and task stay open, and Resume continues them (`_close_stale_runs`). The worker
   records nothing; the janitor's "interrupted" stands. This covers more than one worker process, where decision 1
   cannot help.
3. Unchanged: the janitor still interrupts jobs that no process runs (a worker that crashed or was killed), and
   start-up still interrupts the jobs its host left behind.

## Consequences
- After a sleep, an agent turn continues when the PC wakes. No "interrupted" status, and no Resume needed.
- With more than one worker, a turn that another janitor ended stops within one heartbeat (20 s) instead of running
  on beside its Resume.
- A job whose process is alive but whose event loop is blocked is never interrupted by that process's janitor (which
  is blocked too). Other workers' janitors and the compose health check (liveness file every 10 s) still see it.

## Tests
- Unit (`tests/unit/test_worker_slots.py`):
  - a job whose heartbeat finds it no longer running is cancelled and dropped, and nothing is recorded;
  - a worker shutdown still cancels the job (CancelledError goes up, as before);
  - the janitor passes the jobs its process runs as `keep`.
- Integration (`tests/integration/test_jobs.py`): a stale job in `keep` is spared; without it it is interrupted, and
  its next heartbeat returns False.
