# ADR 0004: Session turns, stop, resume and the event stream (M5)

- Status: accepted
- Date: 2026-12-08

## Context
M5 adds the session flow (plan 4.3, 4.5, 4.6, 4.7, 5.5 "Session turn"). The plan leaves some mechanics open, and a
few edge cases only showed up in the tests.

## Decision
1. **Turn scope until M7.** A turn runs intake (small model, `IntakeResult`, one repair call), then either an ask run
   (mode ask, `/ask`, or intake type `question`) or one task for the role the router picks. The planner, verifier,
   escalation and review come in M7. Until then a task that finishes is marked `passed` without verification.
2. **Ask runs end at the first text answer.** Ask roles have no `finish` tool, so the "nudge once" rule does not
   apply to them.
3. **Stop** = Redis key `cancel:<session_id>` (1 h TTL) plus a publish on the channel of the same name. The worker's
   `CancelWatcher` sets the run's cancel event; the loop and the running command react (measured well under 2 s).
   The key is cleared before a new message or a resume is committed, so a stale stop cannot cancel the next turn.
   Queued turns are cancelled in the database.
4. **Approvals** for policy "ask" commands: the worker writes an `approvals` row, emits `approval.requested`, sets
   the session to `waiting_approval`, and polls the row every 0.5 s. The job keeps its heartbeat while it waits.
   "Allow for this session" matches the exact command text. A stop while waiting marks the approval `expired`.
5. **Resume** runs the turn again for the last user message. The open task is reused (`attempts` + 1) and its task
   message says the worktree keeps the changes made so far. Runs left `running` are closed with outcome
   `interrupted` and a `run.completed` event. Resume is allowed from `interrupted`, `stopped` and `failed`.
6. **Worker restarts.** Besides the 120 s janitor, the worker marks its own running jobs `interrupted` at shutdown
   (`host:pid`) and at start-up (`host:` prefix; the container hostname survives `docker compose restart`). It then
   emits `session.status interrupted`, so the UI updates at once instead of up to two minutes later.
7. **`message.created` commits with the message and the job** (`EventWriter.stage` + `publish`), so it is always the
   first event of its turn even when the worker claims the job immediately.
8. **Busy rule.** A message is refused with 409 `session_busy` while a turn is queued, or while one is running and
   the session is still `running` or `waiting_approval`. The worker sets the session to idle a moment before it marks
   the job done; a message sent in that window is accepted.
9. **SSE details.** The `id` is the per-session seq and `data` is the event payload. `?after=<seq>` works like
   `Last-Event-ID`, for the first connection. The stream subscribes before it replays, and fills any seq gap from the
   table, because events from the API and the worker can be published out of order. `retry: 2000` is sent first.
   A `: ping` heartbeat follows 15 s without a write. The API releases its database connection before streaming.
10. **Session title.** The first title comes from the message text. On the first turn the small model proposes a
    better one (a run of kind `title`); if it fails, the first title stays.
11. **Lists.** `GET /sessions/{id}/messages` is newest first (older pages via `next_cursor`).
    `GET /sessions/{id}/tasks` is added now (plan 4.5 lists it with the plan endpoints).
12. **Fake tool-call IDs** include part of the run ID (`call_<run>_<step>_<n>`), like real provider IDs, so tool calls
    from different runs never share an ID in the transcript.

## Alternatives
- Approvals through Redis pub/sub instead of polling: faster by up to 0.5 s, but a lost message would leave the run
  waiting. The table is the source of truth, and the user's click is not latency-critical.
- Resume by replaying the interrupted run's conversation: needs the full message list stored per step. Starting a new
  run with a note keeps resume simple; the worktree holds the real state.

## Consequences
- M7 inserts the planner branch where the turn now goes straight to one task, and maps outcomes to escalations.
- The web app (M6) can open the stream with `?after=` and reconnect with `Last-Event-ID`.
