# ADR 0040: Sign-in limits per account, and API hardening after the security QA

- Status: accepted
- Date: 2026-12-14
- Changes:
  - plan 4.5 (API table): `POST /auth/login` was "rate-limited (10 per minute per IP)";
  - plan 12 (Auth): "login rate limit";
  - ADR 0019: what the sign-in limit counts, and the `*` in `APP_ORIGIN`;
  - `api/auth.py`, `api/middleware.py`, `api/pagination.py`, `api/sessions.py`, `core/security.py`,
    `core/redis.py`, `main.py`, `.env.example`.

## Context
The security QA pass of the Vercel site (2026-12-14) confirmed these findings:
- **AUTH-SECURITY-01 (major).** The sign-in limit counted per `request.client.host`. Uvicorn runs with
  `--proxy-headers --forwarded-allow-ips='*'`, so that address is the LEFTMOST `X-Forwarded-For` entry, and the
  browser chooses that entry.
  - Through the tunnel the forged value won every time. Through Vercel it won on some requests.
  - Each forged address got a new, empty bucket, so guesses had no limit. Anyone could also fill the owner's bucket
    by sending the owner's address.
  - ADR 0019 said every caller shares one bucket behind the tunnel. That was wrong: each caller had a bucket of their
    own choosing.
- **AUTH-SECURITY-03.** A cursor whose id part held a NUL character was a 500 on four list endpoints, because
  PostgreSQL refuses the byte.
- **AUTH-SECURITY-04.** API answers had no `Cache-Control`, so Vercel added `public, max-age=0, must-revalidate`.
- **AUTH-SECURITY-05.** `/api/v1/docs` and `/api/v1/openapi.json` were open to anyone on the internet.
- **AUTH-SECURITY-06.** An unknown email skipped the Argon2 check, so the answer time showed whether an account
  exists.
- **AUTH-SECURITY-07.** The `*` in an `APP_ORIGIN` entry matched letters, digits and hyphens. So
  `hybrid-agent-*-team.vercel.app` also passed `hybrid-agent-evil-x-team.vercel.app`.
- **AUTH-SECURITY-08.** Any client `X-Request-Id` was echoed back and bound to every log line, whatever its length
  or characters.
- **EXTRA-AUTH-SECURITY-09.** A request header with a non-UTF-8 byte (e.g. `0xe9`) was a 500. The middleware decoded
  headers as strict UTF-8.

## Decision
- **Sign-in limits (01).** Two limits, both checked before the password:
  - **Per account.** The key is `rl:login:acct:<sha256 of the trimmed, lower-cased email>`. After 10 failed sign-ins
    in 15 minutes, the account gets the 429 `rate_limited` answer until the window ends, even with the right
    password. A good sign-in clears the count.
    - Every attempt is counted before the check, so parallel guesses cannot pass the limit together.
    - The email is not stored in Redis. Unknown emails are counted the same way, so the limit does not show which
      accounts exist.
  - **Per address, 30 a minute** (`rl:login:ip:<address>`). The address is now worked out in `auth.client_ip()`:
    - the RIGHTMOST `X-Forwarded-For` entry, because the proxy next to us writes it. Cloudflare appends the address
      that connected to it, and Caddy replaces the header with its own peer;
    - a value that is not an IP address goes into one shared bucket, `invalid`;
    - with no header, the peer address is used.
  - Behind Vercel this address is Vercel's own egress address, which many visitors share. So the limit went up from
    10 to 30, and it is only a second layer.
  - The 429 message is now "Too many sign-in attempts. Wait a few minutes and try again." for both limits.
  - `rate_limit_hit` sets the count and its expiry in one Redis transaction (`INCR` + `EXPIRE NX`). Before, a crash
    between the two left a key with no expiry, which would lock an account forever.
- **`--forwarded-allow-ips='*'` stays** (backend/Dockerfile). Uvicorn still takes the scheme from
  `X-Forwarded-Proto` (the `Secure` cookie, ADR 0019). When the header is present, nothing reads `request.client`
  any more, so the leftmost entry that uvicorn puts there does no harm.
- **Cursors (03).** `decode_cursor` accepts only string values that PostgreSQL can store: no NUL, and no lone
  surrogate from a JSON `\ud800` escape. Anything else is 400 `bad_cursor`. The id part must be a ULID
  (`parse_id`: 26 characters of Crockford base32). The session and message lists check this in `_page_after`.
- **No-store (04).** The request middleware adds `Cache-Control: no-store` to every `/api/` answer that has no
  `Cache-Control` yet, including the CSRF 403. The event stream keeps its own `no-cache, no-transform`.
- **API docs (05).** FastAPI's own docs routes are turned off. `main.add_docs_routes` serves the same two paths
  with a check:
  - a request that came through a proxy (it has `X-Forwarded-For`: Vercel, the tunnel or Caddy) must be signed in;
  - a direct request still gets them without a cookie. This covers `npm run gen:api` against `http://api:8000` and
    the tests that run in-process.
- **Timing (06).** `security.verify_login` runs one Argon2 verify on both paths. An unknown email is checked against
  a dummy hash made once per process.
- **Origin wildcard (07).** A `*` matches one run of letters and digits: `[a-z0-9]+`, with no dot and no hyphen.
  That still covers each deployment's own URL (`<project>-<9-character hash>-<team>.vercel.app`). A git-branch alias
  such as `hybrid-agent-git-main-<team>.vercel.app` now has to be listed in full.
- **Request id (08).** A client `X-Request-Id` is used only if it matches `^[A-Za-z0-9._-]{1,64}$`. Otherwise the
  server makes its own ULID.
- **Header bytes (09).** The middleware decodes headers as latin-1, as Starlette does, so no header byte can cause
  a 500.

## Alternatives
- **Trust a Vercel header instead of the rightmost entry** (`x-vercel-forwarded-for`, `x-real-ip`). It is not
  verified for external rewrites. It would also be forgeable on the direct tunnel URL, where Vercel is not in front.
- **Restrict `--forwarded-allow-ips`** to the compose network. Uvicorn would then pick the first untrusted entry from
  the right, which is close to what `client_ip` does. But it needs the network's address range, which Docker
  chooses, and a rebuilt image. Every other reader of `request.client` would also have to remember the rule. The
  per-account limit is the layer that matters.
- **Lock out with growing back-off, or add a global limit on all failures.** The fixed 15-minute window is simpler.
  A global limit would let one attacker lock out every user.
- **Turn the docs off in the internet-facing setup with a new setting.** That needs a different `.env` per
  deployment, and the owner would lose the docs through Vercel. A sign-in check needs no setting.
- **Match only Vercel's 9-character hash** (`[a-z0-9]{9}`). A project name can also produce that shape, so it is
  not safer. It would only break more addresses.

## Consequences
- **Lockout of the owner.** Anyone who knows the admin email can lock it for 15 minutes with 10 wrong passwords, and
  keep doing so. This is the accepted cost of a per-account limit. The owner can wait for the window to end, or
  delete the key: `redis-cli --scan --pattern 'rl:login:acct:*'`, then `DEL` it.
- Many people signing in through Vercel at the same moment could reach the per-address limit together (30 a
  minute). This is not a concern for a single-user app.
- **The `*` origin is still a backup defence.** Another Vercel account may be able to name a project so that its
  address matches `hybrid-agent-<letters and digits>-<team>.vercel.app`.
  - The main defences are unchanged: the `SameSite=Lax` cookie (vercel.app is a public suffix, so such a host is
    cross-site), and no CORS headers.
  - For the strictest setup, list exact addresses only.
- **Owner's `.env`.** The entry `https://hybrid-agent-*-rjrk9793s-projects.vercel.app` no longer covers the
  git-branch alias. If that alias is used, add it to `APP_ORIGIN` in full.
- **`/api/v1/docs` through `localhost:3400` (Caddy) now needs sign-in.** Sign in first in the same browser.
- **VERIFY after the next deploy:** Vercel keeps the backend's `Cache-Control: no-store` on the `/api/*` rewrite.
  Today it adds `public, ...` only when the backend sends no `Cache-Control`.
- The changes take effect when the `api` service restarts (the dev setup reloads by itself).

## Tests
- Unit `tests/unit/test_security_hardening.py`:
  - `client_ip` takes the rightmost entry; it handles ports, IPv6 and made-up values, and uses the peer when there is
    no header;
  - 10 failures lock the account, even with rotating forged addresses and the right password, until the window
    ends; another email has its own count;
  - a good sign-in clears the count;
  - 30 attempts from one address pass and the 31st is 429, whatever the leftmost entry says;
  - `verify_login` runs one verify with the dummy hash for an unknown email;
  - cursors with NUL, non-strings or a lone surrogate, and ids that are not ULIDs, are 400 `bad_cursor`;
    `_page_after` refuses a made-up id;
  - the origin `*` refuses `hybrid-agent-evil-x-scope.vercel.app`;
  - the middleware: client request ids, a header with byte `0xe9`, `no-store` (an own header is kept), and the
    CSRF 403;
  - the docs and schema: 401 through a proxy without sign-in, 200 when signed in, and 200 when direct.
- Unit `test_core.py::test_origin_check_pattern_for_one_vercel_project`: updated for the narrower `*`.
- Integration `tests/integration/test_security_hardening_api.py` (real Postgres and Redis):
  - rotating `X-Forwarded-For` does not reset the limit, and the keys hold the rightmost address;
  - a good sign-in clears the count;
  - the Redis window is not extended by more hits;
  - a NUL cursor is 400 on `/projects`, `/sessions`, `/projects/{id}/sessions` and `/sessions/{id}/messages`;
  - `/auth/me` is `no-store`;
  - `/openapi.json` through a proxy needs sign-in.
- Unchanged and still expected to pass: `test_m1_api.py`, including `test_login_rate_limit` (10 failures, then
  429), `test_request_id_header` and `test_openapi_loads`.
