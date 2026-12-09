# ADR 0011: Fallback when a run's model stops answering; upload folder ownership

- Status: accepted
- Date: 2026-12-09

## Context
A live check on 2026-12-09 (real NIM models, a zip-imported project) found three faults that the test suite did not
cover:

1. **Zip upload returned 500 on the real stack.** The `ca_uploads` volume had been created owned by root: the
   backend image had no `/data/uploads` folder, so Docker gave the empty volume root ownership. The api runs as
   `app` (uid 1000) and could not write. The tests use a temporary upload folder, and the browser tests use
   templates, so nothing caught it.
2. **The planner failed instead of falling back.** The planner binding is Claude Opus, then GPT-5.5. There was no
   Anthropic key, so the run picked GPT-5.5, whose account has no credits.
   - OpenAI's `insufficient_quota` 429 came wrapped in LiteLLM's `MidStreamFallbackError` (a 503).
   - So it was classified as "retry": 5 retries and about 30 s lost.
   - The pinned run then ended with `model_unavailable`, and the turn failed. Plan 5.2 says frontier roles fall
     back to the best open model.
3. **The same was true for executor runs:** any `ERROR` outcome failed the task, including "this model stopped
   answering".

## Decision
1. **Upload folder ownership.**
   - The backend image creates `/data/uploads` owned by `app`, so a new volume starts writable.
   - The worker, which runs as root, hands the folder to uid 1000 at start-up (`ensure_upload_dir`), which repairs
     existing installs.
2. **Errors are classified by their cause.** `root_error()` follows `original_exception`, so a wrapped quota error is
   "out of credits": the endpoint is parked for 60 minutes and not retried.
3. **A run whose pinned model stops answering is E7** (switch model within the role, once).
   - Executor runs: the orchestrator maps `ERROR` + `model_unavailable` to E7, which ends the run, builds a handoff,
     and starts a new run on the same role. The parked endpoints are skipped, so the next model is chosen.
   - **If no other model is left for the role, the task escalates** to the frontier executor with the same handoff
     (E2-style), instead of failing.
   - Planner runs get up to 3 model tries; frontier roles reach the open-model fallback of plan 5.2.
4. **The models a task or planning step already left are avoided explicitly** (`ExecutorJob.avoid_models`, passed to
   the registry as excluded endpoints). Two later live runs showed that the 5-minute unhealthy mark is not enough: a
   planner stream on MiniMax stalled for 6 minutes, and the next try picked GPT-5.5 again, whose mark had expired. A
   model that sent unparseable tool calls (E7) is healthy, so without this the switch could pick it again.
5. **A stalled stream is cut.** After the first chunk, a gap of 120 s (`STREAM_IDLE_TIMEOUT_S`) raises a timeout,
   which is retried and then moves on like any other failure. The first chunk is not limited, because a reasoning model
   may think silently for minutes. The 600 s request timeout still applies. (Narrowed by ADR 0015 D2: the first chunk
   now has a 180 s limit, except for models that may reason silently: GPT-5.5, Gemini and Claude.)

## Consequences
- A provider outage or an empty account costs one failed call per endpoint, not a failed task.
- The UI still shows the error event of the failed run, followed by the escalation note for the new run.
- The browser tests could not be run on 2026-12-09: package downloads from PyPI were at about 2 KB/s, so the
  fastapi template's `pip install` setup never finished. The same suite passed 68/68 earlier that day.
