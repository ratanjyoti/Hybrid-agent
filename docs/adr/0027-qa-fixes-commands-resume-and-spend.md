# ADR 0027: Server commands, Resume after Stop, one turn per click, and less frontier spend

- Status: accepted
- Date: 2026-12-13

## Context
A QA pass on 2026-12-13 found behaviour that differed from the plan or wasted money:
- `/test`, `/review` and `/compact` (FR-S7) were parsed but the turn never read them. Each one ran as a build turn
  with empty text: an intake call, then an executor run on nothing.
- Resume after a Stop ran the intake again, and for a plan it ran the planner again. A Stop marks the task cancelled,
  and Resume only looked for tasks a worker restart had left running.
- Two clicks on Approve, Resume or Retry (or two tabs) could each start a turn for the same session.
- One-shot calls (intake, judge, advisor, review, logic check) were made even after the task, session or month budget
  was spent. Only executor steps checked the budgets.
- The Usage page showed $0.74 of frontier spend. About $0.60 of it was demo-mode prices of `fake-*` models. The real
  $0.14 on Sonnet came from one chain: MiniMax re-read files (ADR 0026), the budget ran out twice, Kimi was
  unreachable, and the model switch (E7) found "no other model" with only an NVIDIA key, so the task went to Sonnet.

## Decision
1. **Server commands do one fixed job each**, with no intake and no executor run (`SessionTurn._server_command`).
   Each one ends with a summary card and an assistant message, so the next turn sees the result.
   - `/test` runs the verifier ladder on the session worktree now. It makes no model call.
   - `/review` reviews every change of the session (diff from the session's base commit) with `reviewer_lite`, the
     open reviewer. A review the user asks for should not cost frontier tokens; risky changes in a task still get
     the frontier reviewer as before (ADR 0013, F8). Text after the command is passed to the reviewer as the request.
   - `/compact` folds every earlier message into the session summary (ADR 0010) now.
2. **Resume after a Stop goes on with the stopped work.** The task the Stop cancelled during that turn (created after
   the turn's message) is reopened, together with the plan tasks the Stop cancelled after it. Tasks the user skipped
   stay skipped. The resumed run is told it was interrupted.
3. **One turn per click.** Starting a turn takes the session row lock (messages) or claims the row with a conditional
   update (`claim_status`: Resume, plan approve and reject, approval decisions). The second request gets 409.
4. **Budgets hold for one-shot calls.** `_utility_call_once` checks the task, session and month budgets first. A spent
   budget raises `budget_reached`. Each caller already handles a failed call: the intake falls back to a feature,
   and the title, history summary, judge, advisor, review and logic check are skipped. The executor loop then stops
   at its own budget check, before its first model call, with the budget error as before.
5. **Less frontier spend.**
   - Nemotron 3 Ultra (free on NIM) is the last hybrid `open_executor`, so an E7 switch has a third NIM model before
     it escalates to Sonnet.
   - Nemotron 3.5 Super VL 120B (free on NIM, added at the owner's request) comes after it. It also comes before
     Claude Haiku in hybrid `ask`, `reviewer_lite` and `checker`, and is the last fallback of the `open_only` planner,
     reviewers, `frontier_executor`, `ask` and `checker`. Its thinking is on (NVIDIA's sample request) and is
     switched off through `chat_template_kwargs` for roles with `thinking: false`.
   - NIM answers 400 "DEGRADED function cannot be invoked" while a model's host is down. That is now an endpoint
     error, so the next model takes the step. Before, it was a bad request and the task failed at its first step.
   - The Usage page leaves `fake-*` calls out when the app runs in live mode.
6. **Time limit per turn.** A task's 30-minute limit counts from the start of the current turn's work on it, not from
   the first attempt. A Retry an hour later no longer hits the limit at its first failed check.
7. **A Stop or an error outside the executor loop closes the task and its run.** A Stop during checks, the review or a
   replan marks the task cancelled and the run closed. A worker shutdown still leaves them open for Resume.
8. **An interrupted evaluation run closes its sessions.** Evaluation sessions run inside the run's job and have no
   job of their own, so a worker restart left them "running" for good. They are now marked interrupted with the run.

The LLM fixer's changes in the same pass:
- An evaluation item is stopped at the run's cost cap, checked every 5 s. Before, the cap was checked only between
  items (refines ADR 0009).
- `Registry.select(avoid=...)` prefers other families for the logic check but still uses an avoided frontier model
  before an open fallback (refines ADR 0016).

The sandbox fixer's changes in the same pass:
- **Push isolation (refines ADR 0020).** A push now runs in a fresh container, from a new bare repository that
  borrows the project's objects but none of its hooks or git config. It uses `--no-verify`, no credential helper and
  no global config. No git command runs in the agent's repository while the token is set. Before, a hook or a URL
  rewrite the agent had planted could read the token.
- **Checkpoint ref.** The session's last checkpoint is kept in `refs/ca/checkpoints/<session_id>`. When the agent
  committed on its own, the clean tree still counts as a checkpoint, and Undo goes back to the last checkpoint
  instead of removing the task before it.
- **One maintenance container per operation** (`ca-imp-<project>-<random>`), so two imports, pushes or cleanups no
  longer remove each other's container.
- **A line cut by `fileops` ends with `[... N more characters on this line]`.** The runtime refuses to write that
  marker back into a file.

## Consequences
- `/test` is free. `/review` costs one open-model call, and `/compact` one small-model call.
- A stopped turn resumes where it stopped and does not pay for intake and planning again.
- With only an NVIDIA key, a task reaches Sonnet only after three open models failed, the advisor answered, and the
  rules still escalate. The `open_only` policy keeps a session off frontier models entirely.
