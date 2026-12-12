# ADR 0024: Wait out a host's rate limit before moving to the next model

- Status: accepted
- Date: 2026-12-12

## Context
The owner runs the app on free tiers only: three NVIDIA NIM keys, and a local model in LM Studio. NIM limits each key
to a number of requests per minute and answers a 429 when the limit is reached. ADR 0017 rests a refused key for
60 s and moves the call to a spare key at once. When all three keys were resting, the call fell back to the plain
retry loop (plan 5.11): backoffs of 1, 2, 4, 8 and 16 s, about 31 s in all. Each retry went to a key that was still
resting, so it got another 429. After that the endpoint was marked unhealthy and the call moved to the next model.

In the live evaluation on 2026-12-12 this switched models often. The next model was slower (Kimi stalls on NIM) or,
in the hybrid profile, paid. The 429 would have cleared within the minute.

## Decision
A plain 429 (not an out-of-credits refusal, which still moves on at once) is waited out for up to
`RATE_LIMIT_WAIT_S` = 60 s per endpoint and call, before the endpoint is marked unhealthy:

- Each wait is the longest of: the usual backoff, the host's `Retry-After` header (numeric seconds), and the time
  until the first resting key of the host is ready again. With three keys that is usually one wait of just under a
  minute, not five short retries.
- The waits are bounded by `RATE_LIMIT_WAIT_S`; `max_retries` does not stop them (they still raise the backoff step).
- A call with a timeout (quick calls: intake, judge) waits no longer than its timeout.
- 5xx errors, timeouts and stalled hosts keep the existing behaviour.

Each wait is logged as `llm.rate_limit_wait` (endpoint, seconds). The UI does not show it yet: no caller passes
`on_retry` today, so a waiting step looks like a slow step.

## Consequences
- Fewer switches to slower or paid models on free tiers. A step may now take up to a minute longer when every key is
  over its limit.
- If the limit lasts longer than a minute, the behaviour is the same as before: the call moves to the next model.
