# ADR 0047: A public site on Render, with the worker on the owner's PC

- Status: accepted for accounts, limits and the Render image. The worker's place, the database and the models were replaced
  the same day by ADR 0048: the site has to work while the PC is off, and has to be free.
- Date: 2026-12-21
- Replaces the owner decision of 2026-12-16 (a Linux server, not Render) for this deployment. ADR 0018 and ADR 0019 (Vercel)
  stay as they are and keep working.
- Changes:
  - plan 2 and 12: the app was for one user; with `SIGNUP_ENABLED` anyone can make an account;
  - plan 4.1: the API and the worker may run on different machines;
  - plan 4.4: `users.is_admin`, `llm_calls.user_id` (migration `0004_visitors`);
  - plan 11: a Render image, a Blueprint and a compose file for the worker.

## Context
The owner wants a link that anyone can open and use. Render cannot run the whole app: its services get no Docker engine
and no privileged mode (Render staff on the community forum), and the worker needs one for the sandboxes. Asked on
2026-12-20, the owner chose "Render plus this PC" for where the code runs, and "visitors sign up" for who may use it.

Until now there was one account, trusted with everything: keys, routing, evaluations, the server's GitHub token, the
whole budget. Its code ran in containers that can reach the PC and its home network. Neither is acceptable for strangers.

## Decision
**Where things run**
- One Render web service: Caddy, the Next.js server and the API in one container (`deploy/render/`). One service because
  a free service cannot receive private traffic from another. If one of the three processes ends, the container stops
  and Render restarts it.
- Render Postgres and Key Value. Both accept connections from outside, with their passwords over TLS, because a home
  address changes.
- The worker runs on the PC (`deploy/docker-compose.render-worker.yml`). It only makes outgoing connections, so nothing
  on the PC is opened. Uploaded zips are on Render: the worker fetches each one with a token signed with
  `APP_SECRET_KEY`, valid for that project only.
- It runs next to the local app. `SANDBOX_PREFIX` gives its containers other names and labels, so the two workers never
  clean up each other's.
- The worker sets a Redis key every 10 s. `GET /api/v1/status` reports it, and the site shows "The agent is offline"
  when it is gone (the PC sleeps). Messages wait in the queue.

**Accounts**
- `POST /auth/signup`: email and password (10 characters or more). At most 5 per hour from one address, 50 a day, and
  `MAX_USERS` in all.
- Admin only: provider keys, routing, model tests, evaluations, the auto-approve default, and the server's
  `GITHUB_TOKEN`. A test lists every route that is open or needs only an account, so a new one has to be decided on.
- Visitors see only their own projects, sessions, usage and spending.

**Limits per visitor**: USD 1.00 of model calls a month, 5 projects, 1 running turn. The monthly limit counts by account
(`llm_calls.user_id`), so deleting a project gives nothing back. The site's own monthly limit still applies on top.

**Visitors' code on the PC**
- Sandboxes are on a Docker network without a route out and without an address on the host. Their only way out is a Squid
  proxy that allows package registries and git hosts, on ports 80 and 443, and refuses private addresses.
- The worker refuses to start with `SIGNUP_ENABLED` and without that network and proxy.
- A project may use 1 GB. At most 3 sandboxes run at once; the one unused longest makes room. All of them stop when the
  drive has less than 10 GB free. That check reads the real drive, because Docker's virtual disk reports free space the
  drive does not have.

**Models**: `ALLOW_TRIAL_ENDPOINTS=false`. NVIDIA's free endpoints are for trials, not for a public service, so visitors'
work runs on paid models. The owner saves the keys on the site's Settings page. They are stored encrypted with
`APP_SECRET_KEY`, which the worker has too.

## Alternatives
- **Everything on a rented Linux server** (ADR 0018, the decision of 2026-12-16). Better: it does not depend on the PC,
  and visitors' code stays off it. The owner chose Render when asked again. The new account and sandbox limits work
  there too, so moving later is only a new place for the worker.
- **Render services without sandboxes.** Rejected: commands would run next to the database password and other
  visitors' files.
- **A guest mode without accounts.** Rejected: no way to keep people's work apart or to limit spending per person.

## Consequences
- **When the PC is off or asleep, the site opens but the agent does not work.**
- **Strangers' code runs on the PC.** The containers have no extra rights, no network and small limits, but a flaw in
  Docker or the kernel could let code out. On Docker Desktop it would first be inside Docker's own virtual machine,
  which also holds the PC's other containers.
- Sandboxes share one network, so a program that listens in one can be reached from another.
- There is no email check and no password reset: the admin cannot be sure who somebody is.
- The new site starts with an empty database. Local projects stay local.
- Render's free plans: the web service sleeps after 15 minutes without visitors (about a minute to wake), Postgres is
  deleted 30 days after it was made (plus 14 days' grace) and has no backups, and the free Key Value has 50 connections.
  Each open session page holds one, so about 40 people can watch sessions at once.
