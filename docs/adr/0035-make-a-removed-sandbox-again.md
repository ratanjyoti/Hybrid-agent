# ADR 0035: A sandbox container removed under a running turn is made again

- Status: accepted
- Date: 2026-12-14
- Changes: plan section 4.5 (sandbox manager), `app/sandbox/manager.py`.

## Context
On 2026-12-14 a live session on the humanize project had finished its work. Its own tests passed (769) and the
system's setup and test checks passed. Then the turn ended "The turn failed with an internal error (NotFound)":
- The integration suite ran at the same time on the same Docker host. `test_sandbox.py`'s janitor test called
  `manager.janitor(keep_sessions=set())`, which removes every session sandbox on the host, the live one included.
- The logic check's next command got docker `404 No such container`. The logic check was skipped ("could not run"),
  the review could not read the diff, and the next command took the turn down.

The sandbox manager already handled a *stopped* container: `stop_idle()` stops idle sandboxes and the next command
starts them again (409). It did not handle a *removed* one, although nothing is lost when that happens. The worktree,
the branch and the caches are on the project volume, not in the container.

The test was fixed (commit 42352ea: it keeps the other sessions). A container can still go for other reasons: a
`docker rm`, Docker Desktop pruning, or another stack on the same host.

## Decision
1. `ensure_container` records the arguments each container was made with (`_specs`, by name).
2. When a command (`exec`, `exec_stream`) or a file copy (`put_archive`) gets 404 for a container this process made,
   the manager makes it again with the same arguments: name, project volume, labels, limits and network. It then
   points the caller's `Container` object at the new one (`attrs` replaced, as `Container.reload()` does) and runs the
   command again. Commands running at the same time may race to recreate it; the loser takes the winner's container
   (409).
3. A container removed on purpose (`remove_container`, the janitor) is forgotten, so a stray command never brings it
   back. A container this process did not make (no record, for example after a worker restart) raises the 404 as
   before.

## Consequences
- A sandbox removed during a turn costs one container start (about 1 s). The turn goes on, and its files are as they
  were. A command that was running inside the old container at that moment is lost and reports its own error, as when
  a command is killed.
- Anything installed outside the volume is gone: `pip install` into the image's Python, system packages, `/tmp`. The
  pip, uv and npm caches are on the volume (`/workspace/.cache`), so installing again is quick. A `.venv` or
  `node_modules` inside the worktree stays.

## Tests
`tests/unit/test_sandbox_parts.py`:
- a container removed from outside is made again with the same arguments, for a command, a streamed command and a
  file copy, and the same object reaches the new container each time;
- a container removed on purpose is not made again.
