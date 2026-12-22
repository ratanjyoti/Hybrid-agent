# ADR 0050: Checks are detected from the session's worktree, and pip build failures are fixable

- Status: accepted
- Date: 2026-12-22
- Changes plan 5.10: the check commands are detected again while a session runs, not only at import.
- Changes ADR 0012: a new fixable environment kind, `package_build`.

## Context
A session asked for a new game in a project that started empty. The project was imported with no files, so the
detection at import found no check commands (`verify_detected.source = none`). The executor then wrote a
`requirements.txt` (pygame, pytest) and tests, but the checks were never detected again. Every task passed with "No
automatic checks are configured": `pip install -r requirements.txt` never ran.

That install would have failed. pygame 2.6.1 has no wheel for the sandbox's Python 3.15, and pip cannot build it from
source without SDL. The user found out only when they ran it by hand. The tests the agent wrote skip themselves when
pygame is missing, so they passed without it.

Had the install run, the failure would not have been seen as an environment problem either: its "sh: 1: sdl2-config:
not found" lines are indented, so no rule in `envcheck` matched, and the escalation would have treated it as a code
failure.

## Decision
**Detect the checks from the worktree as it is now.** `worktree_verify()` (`sandbox/workspace.py`) takes the same
snapshot as the import and puts the project's settings on top (they still win, plan 5.10). It runs:

- when a turn opens its sandbox (`SessionTurn._sandbox`), so a session sees what earlier sessions merged;
- before every run of the verifier (`Verifier.run`, through `SandboxHandle.refresh_verify`), so a requirements file,
  a package.json or the first tests that this run added are checked at once. A changed lock file already makes setup
  run again (its marker hashes them);
- in the `run_tests` tool when no test command is known yet.

**The checks only grow during a session** (`detect.grow`). The files detection reads are files the agent edits, so a
refresh adds the commands it finds but never removes or replaces one: deleting a requirements file, or an
`.agent/agent.yaml` the agent writes (say with `test: ["true"]`), cannot take a check away. A Node install command the
checks already run stays: their own `npm install` writes the package-lock.json that would otherwise turn it into
`npm ci`, which fails on every later change to package.json. The project's settings still win last (`merge_settings`).
An `.agent/agent.yaml` the project did not have at import was written in a session: in every later turn too, it adds to
the checks the files give instead of replacing them. A project's own agent.yaml still replaces detection (plan 5.10).

**pytest only for Python tests.** The sandbox's snapshot now says whether there are Python test files
(`has_py_tests`: `test_*.py`, `*_test.py`, or `.py` files under a top-level `tests/` or `test/`, among all files).
Before, any test file counted, so a JS project with tests got a pytest stage as soon as a requirements file appeared,
and pytest exits 5 when it finds nothing. An older sandbox does not send the flag; detection then works as before.

The new values are copied into the one `VerifyConfig` object the verifier, the logic check and the tools share
(`VerifyConfig.update_from`). The logic check reads its single-file runner from that object each time, and chooses its
language from the narrowed test command first (a project can now have both languages). When it found failing cases
earlier but no runner is left, it asks for a review instead of failing. On an error the checks stay as they were. The
stored `verify_detected` of the project is not changed: the worktree belongs to one session until it is merged.

**pip build failures are a fixable environment problem (`package_build`).** `envcheck.classify` looks for pip's
build failure messages ("Failed to build 'x'", "Failed building wheel for x", "Could not build wheels for x", and the
generic ones) before the "not found" rule. The guided retry tells the executor to choose a version or an alternative
package that has a wheel for this Python (and how to check that with `pip download --only-binary=:all:`), not to
install system packages, and not to make tests skip. A second failure escalates, as for any fixable problem. A failed
editable build of the project itself (`pip install -e .`) stays a code failure: its build configuration is the code's.
A lock file that no longer matches package.json (npm, yarn, pnpm) is a fixable missing dependency. An environment retry
now shows the check output after the guidance; before, the model saw only the guidance.

**The executor prompt** says that packages go in the dependency file (for package.json through `npm install <name>`,
which updates the lock file) and that tests must not skip themselves when a package is missing.

## Consequences
- One more `fileops snapshot` call per turn and per verification (a directory listing and `git ls-files`, well under a
  second).
- A command that came from a file the agent later moved away keeps failing for the rest of that turn; the next turn
  starts again from the project's stored checks. A command found at import stays for good, as before this ADR.
- The sandbox image must be rebuilt for `has_py_tests` (`docker compose --profile build build sandbox`; hosted
  sandboxes get the new `fileops.py` with their template).
- A project with neither tests nor a dependency file still has no checks; the message now says what the checks are
  detected from. A plain Python project with tests but no requirements file or pyproject.toml still needs
  `.agent/agent.yaml`, as before.
- The verification card in the frontend keeps its own fixed "no checks" text (changing it needs a frontend deploy).
  The new backend text is the `/test` reply and the stored verification row.
