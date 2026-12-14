# ADR 0034: An executor run that changed no file after 8 steps gets one note to start writing

- Status: accepted
- Date: 2026-12-14
- Changes: executor loop (`agent/loop.py`), `routing.yaml` defaults (`write_note_steps`), executor prompt rule 2.

## Context
After ADR 0032 the live check ran the percentage task on the humanize project again (policy `open_only`, $0). File
views now stayed whole and no run was stopped for re-reading. Even so, MiniMax M3.1 Flash wrote nothing:
- **Run 1:** 17 steps, none of them a change. It read `number.py`, the tests, `i18n.py`, the locale `.po` files and
  the docs. It searched the git history for an existing `percentage` three times, then ran `git fsck --lost-found`
  and looked in the pip cache. Each step carried about 14k tokens (at most 17.8k), so the run reached the
  240,000-token budget (E5).
- **Run 2** (fresh restart, same model): 20 steps of the same kind (translations, doctest settings, `git log -S`),
  then E5 again.
- Only the advisor's fix plan got the change written. Kimi K3.1 Pro, following the plan, changed the three files in
  its first step.

The loop detector does not catch this. Every command is different, so each step counts as new information.

What the finished live runs show (all executor runs in `runs` and `tool_calls`):

| executor | finished runs | step of the first change: median | 90 % | max |
| --- | --- | --- | --- | --- |
| Kimi K3.1 Pro (open) | 7 | 4 | 6 | 6 |
| MiniMax M3.1 Flash (open) | 3 | 4 | 5 | 5 |
| MiniMax M3.1 Flash (frontier role, open_only) | 2 | 4 | 5 | 5 |
| Nemotron 3 Ultra (frontier role, open_only) | 2 | 3 | 4 | 4 |
| Claude Sonnet (frontier) | 1 | 2 | 2 | 2 |

Runs that took 8 or more steps without a change ended badly: MiniMax ran out of budget 5 times, looped twice, was
stopped twice and failed once. Nemotron 3 Ultra ran out of budget twice.

## Decision
1. **The note.** An executor run (its tools include `write_file`) that has changed no file after `write_note_steps`
   steps (8) gets one user note:
   > You have used 8 steps and no file has changed yet. You have read enough to start: make the change the task asks
   > for now, then run the tests, which show what is still missing. Leave out what the task does not mention (other
   > modules, translations, packaging, the project's history). If no change is needed, call finish and say why.

   "Changed" means the worktree marker moved during this run, so a command that changes nothing does not count. The
   note is sent once per run and never with the ADR 0031 done note (tests passed with no change since). Ask mode and
   the planner read only, so they never get it. `write_note_steps: 0` turns it off.
2. **Prompt.** Executor rule 2 adds: do what the task asks and no more (other modules, translations, packaging are
   not part of it), and start changing files as soon as you know where the change goes.
3. Unchanged: the run's budgets, the loop detector, and the escalation ladder (restart, advisor, frontier).

## Consequences
- None of the finished runs above would have seen the note.
- A task that really needs a long investigation before its first change (a hard bug) gets the note too. It says "if
  no change is needed, call finish", and it is only a note: the run goes on as before.
- One more user message per affected run (about 90 tokens).

## Tests
`tests/unit/test_executor_loop.py`:
- a run that only reads gets the note once, right after step 8;
- a run that changed a file, a run without write tools, or `write_note_steps: 0` gets no note;
- a command that changes nothing does not count as a change.
