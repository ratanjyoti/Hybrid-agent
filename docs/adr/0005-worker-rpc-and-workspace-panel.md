# ADR 0005: Worker RPC for the workspace panel, terminal jobs, checkpoints and undo

- Status: accepted
- Date: 2026-12-08

## Context
The right panel (plan 7.4: Changes, Files, Terminal) needs to read and change files in a session sandbox. Plan 4.1
gives only the worker the Docker socket; the API must not get it. Plan 4.5 lists the endpoints but not how the API
reaches the sandbox. "Undo last task" (plan 4.5, 7.4) needs checkpoints, which the plan creates after verification
(M7). The M6 acceptance check already runs "revert the file; undo".

## Decision
1. **Request/reply over Redis** (`app/rpc.py`). The API pushes `{id, op, args, deadline}` onto the list
   `rpc:requests` and waits with BLPOP on `rpc:reply:<id>`. The worker pops requests (at most 8 at once), runs the op
   from `app/sandbox/session_ops.py`, and pushes the reply, which expires after 60 s. Requests past their deadline are
   skipped. No reply within 30 s (120 s for merge) gives 503 `worker_unavailable`. Unexpected errors return a generic
   message; the details stay in the worker log.
   Ops: `tree`, `file_read`, `file_write`, `changes`, `change_file`, `revert`, `undo`, `merge`.
2. **Terminal commands are jobs** (`terminal_command`), not RPC. They stream their output as `tool.started`,
   `tool.output` and `tool.completed` events with `run_id: null` and `source: "user"`, so the Terminal tab shows them
   in one stream with the agent's commands. Stop publishes on `terminal-stop:<session_id>`, which kills the process
   group. One terminal command runs at a time per session (409 `terminal_busy`). The command policy applies: "deny"
   is refused (400 `command_blocked`); "ask" is allowed, because the user is the one asking.
3. **Checkpoints from M6.** A task that finishes is committed on the session branch (`agent: <task title>`), and the
   commit is stored in `tasks.checkpoint_commit`. M7 moves this after the verifier ladder.
4. **Undo** (`POST /sessions/{id}/undo`): if the worktree has uncommitted changes, reset to the last checkpoint (and
   mark the latest task without a checkpoint `undone`); otherwise reset to the checkpoint before the last one (or the
   session base) and mark that task `undone`. A new task status `undone` records it, and a `task.status` event
   tells the UI. Nothing left: 409 `nothing_to_undo`.
5. **Merge** first commits any uncommitted changes (`agent: changes before merge`), then merges the session branch
   into the project's default branch (`--no-ff`). A conflict aborts the merge and returns 409 with the file list.
6. **Agent running.** Save, revert, undo and merge return 409 `agent_running` while a turn runs or waits for approval;
   save and revert accept `force: true` (the UI asks first).
7. **Secret files** (`.env`, `.env.*`, `*.pem`, `id_rsa*`, `*.key`) appear in the tree, marked `secret`, but their
   content is not shown or editable unless the session allows secret files.

## Alternatives
- Give the API read-only Docker access: against plan 4.1, and a read-only socket still allows container control.
- HTTP server inside the worker: needs a port, service discovery and auth between containers; Redis already connects
  both and needs nothing new.
- Run terminal commands through the RPC: replies would have to wait for long commands, and the output needs to stream
  anyway.

## Consequences
- With more than one worker, any worker can answer an RPC request; terminal stop reaches whichever worker runs the
  command, because every worker running one listens on the channel.
- The worker must run for the right panel to work; the UI shows the 503 message when it does not.
