# ADR 0049: Hosted sandboxes at Vercel instead of E2B

- Status: accepted
- Date: 2026-12-22
- Replaces from ADR 0048: the section "Sandboxes at E2B" and what follows from it. The rest stays.
- Changes plan 6: a project's files may be on a drive at Vercel instead of a Docker volume.

## Context
The public site has to be free (owner, 2026-12-21). E2B gives USD 100 once, after which the site stops for good, and it
asks some accounts for a card. Vercel's Hobby plan includes sandboxes every month, without a card, and stops at its limit
instead of sending a bill. The owner already has an account there and chose it on 2026-12-21.

Checked on the real service, 2026-12-21, region `pdx1`:

| Free per month | |
|---|---|
| Active CPU | 5 hours |
| Memory | 420 GB-hours |
| Starts | 5,000 |
| Traffic out | 20 GB |
| Drive reads, drive writes | 30 GB each |

- A sandbox runs for at most 45 minutes, 10 at once.
- Drives are at least 1 GiB, 15 GiB in total. One sandbox at a time can have a drive mounted.
- A start takes 1 to 3 s. Files on a drive survive the stop, the time limit and a deleted sandbox.

## Decision
`SANDBOX_BACKEND=vercel`. `HostedManager` keeps the interface of `SandboxManager`.

**One drive per visitor, throwaway sandboxes.** The drive (1 GiB) holds the files of all projects of one person. At most
one sandbox per person has it mounted. The sandbox ends 2.5 to 5 minutes after the last command and is replaced after 28
minutes; the next command starts a new one from a template (`app/sandbox/hosted_template.py`). There are no snapshots, so
nothing is stored twice.

**Sessions are slots in that sandbox** (`sandbox/agent-tools/enter.sh`, `slot.sh`, `run.py`).
- Each has its own `/tmp`, home folder and control group. The control group ends every process of a command, which
  Vercel's own "kill" does not.
- Commands run as `agent`, without capabilities, without `sudo`, and cannot see the drive's other projects.
- A push to GitHub runs as `courier`, so code of the agent cannot read the token.
- A session without network gets a network namespace of its own.
- Only the addresses in `config/sandbox-domains.txt` can be reached.
- `run.py` ends when the command ends. Vercel waits until nobody holds the output, so one server started in the background
  would have kept a command running until its time limit.
- `/tmp` and package caches are lost with the sandbox. Tools in the home folder and the project stay.

**Limits below Vercel's own** (`app/sandbox/hosted_usage.py`, table `sandbox_runs`). At Vercel's limit everything of the
owner's account that uses sandboxes would stop until the next month, so the site stops first.
- In any 31 days: 4 hours of CPU, 340 GB-hours, 16 GB out, 4,000 starts.
- Per visitor: 6 minutes of CPU in 24 hours. The admin has no such limit.
- A sandbox reports its CPU time while it runs, and Vercel's own figure replaces that after the stop. A command that
  crosses a limit is ended and the visitor reads why.

**Room for 15 people with files.** When all drives are taken, the one unused longest is deleted if nobody used it for 7
days (never the admin's). Otherwise the new visitor reads that there is no room. The sign-up page says that unused files
can be deleted, and a project whose files are gone says so.

## Alternatives
- **E2B** (ADR 0048): the credit ends, and the wish was no one-time credit.
- **Persistent sandboxes with snapshots.** Every stop stores a snapshot, which counts against the free storage; a stop
  takes longer and a visitor's projects would each need one.
- **One sandbox per project.** Twice the starts and memory for someone with two projects, and 15 projects in all.
- **Files in Postgres or at another storage service.** Copying them in and out at every start is slow and can lose the
  last changes when a sandbox ends by itself.

## Consequences
- **Terms.** Vercel's Hobby plan is for "personal or non-commercial use". The owner was told and agreed. A commercial site
  needs a paid plan.
- **Capacity.** 4 hours of CPU a month is about 8 minutes a day for everybody together. Waiting for a model costs none.
- Each command needs about 1 s more than on local Docker. A 3 MB upload took 17 s from the owner's PC.
- The site holds a Vercel token. Vercel has no token for sandboxes only, so it can change the owner's other Vercel projects
  in that team. It is a secret on Render, masked in logs, and never enters a sandbox.
- E2B's code, settings and tests are gone.
- Tests: `TEST_SANDBOX=vercel` runs the integration tests with `HostedManager` on local Docker
  (`tests/support/docker_vercel.py`). What only the real service can show was checked by hand, see `docs/progress.md`.
