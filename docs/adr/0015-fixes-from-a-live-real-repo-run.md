# ADR 0015: Fixes from a live run on a real repository

- Status: accepted (D1 to D5 built and unit-tested; D3 still needs a live Anthropic check)
- Date: 2026-12-11
- Changes: plan section 5.10 (auto-detection for Python projects), the model client's timeouts and retries,
  ADR 0013 L4 (the open executor's token budget), and ADR 0010 (the response cache)

## Context
The evaluation tasks use three small fixture repos, and each of them has an `.agent/agent.yaml`. To check the app on a
real codebase, the owner asked for a live run on a hard repository. The run used pallets/click (12.5k lines of
source, 2,651 tests), imported without `.agent/agent.yaml`. The task was a real upstream fix (commit 7e2545f), with
that fix's tests as hidden tests. The run, and the checks done to prepare it, found three problems.

## D1: Detected checks only use tools that setup installs
Plan 5.10 says to lint with `ruff check .` "if ruff is configured or installed", to typecheck with `mypy` "only if
configured", and to test with `pytest -q` when tests exist. On click this gave checks that fail before the agent changes
anything:
- pytest is in the `tests` dependency group, and setup installed only `dev`;
- mypy is configured, but it is in a separate `typing` group, so `mypy .` was "command not found";
- `fix = true` in click's ruff config made `ruff check .` rewrite files.

The verifier has no baseline, so every task on such a repo would fail verification.

**Decision.** For a `pyproject.toml` with a `[project]` table, detection works out which packages setup installs: the
dependencies, the `dev` extra or group, `{include-group}` entries, and self-references such as `pkg[test]`.
- When tests exist and setup does not install pytest, setup also installs the first `test`, `tests` or `testing` extra
  or group, or else runs `pip install pytest`.
- Lint runs only when setup installs ruff. Typecheck runs only when mypy is both configured and installed.
- Lint is `ruff check --no-fix .`, so a check never edits the user's files.
- Typecheck is `mypy` (not `mypy .`) when `[tool.mypy]` has its own `files` list.

Projects with only requirement files keep the old rules, because their contents are not read. Code:
`sandbox/detect.py`.

## D2: A stalled endpoint is left after 180 s, not after up to an hour
An NVIDIA NIM model (GLM-5.3-flash) accepted connections and never sent a byte. The other NIM models answered in 1 to
40 s. Quick calls (title, intake, judge) already had short timeouts. Agent steps waited `REQUEST_TIMEOUT_S` (600 s) on
each of up to 6 attempts before trying another endpoint.

**Decision.** `FIRST_CHUNK_TIMEOUT_S = 180` covers both the request and the first stream chunk. When it runs out, the
call raises `StalledEndpoint`, the endpoint is marked unhealthy, and the next endpoint or model is tried with no
retries. After the first chunk, the 120 s idle limit applies as before. Code: `llm/client.py`.

The limit does not apply to models that may reason silently before their first byte. These are the models with
`supports.reasoning_effort` (GPT-5.5 sends no reasoning on Chat Completions; Gemini 3.5 Flash) and Claude (thinking
is on by default, `quirks.keep_thinking_blocks`). For them only the 600 s request timeout applies, as in ADR 0011
point 5. This narrows ADR 0011 point 5: the first chunk is now limited for every other model. The models that stream
their reasoning (Kimi, MiniMax, Nemotron, GLM) send their first chunk within seconds when the host is healthy.

## D3: A thinking block rejected after a history edit is sent again without thinking blocks
Claude 5.5 models (Opus, Sonnet, Haiku) bind each thinking block to the exact history before it: the system prompt,
the tools and every earlier message. Observation masking (ADR 0013 C4) and compaction edit old tool results, and the
client sends thinking blocks back (`keep_thinking_blocks`). When this check fails, Anthropic's docs say a request
"might or might not get a 400" ("The block is bound to a different conversation"). A 400 was a `bad_request`, so the
run stopped.

**Decision.** On that specific 400, for a request that carries thinking blocks, the client retries once with no
thinking blocks, which the docs list as a valid history. The caller's history is not changed. The client logs
`llm.thinking_binding_mismatch` each time.

**VERIFY with a working Anthropic key.** Run a Claude executor session long enough for masking to start, then check
the log:
- No mismatch warnings, and no 400s: the account is not enforced. Leave the guard in place.
- Many mismatch warnings: an extra failed request every step after masking starts. Instead, set
  `thinking: {type: adaptive, block_binding: {prefix_mismatch_behavior: drop_block}}` and the
  `thinking-binding-controls-2026-08-01` beta header in the Anthropic endpoints' `params`. The API then drops only the
  stale blocks.

## D4: The open executor's token budget fits its step limit
ADR 0013 (L4) gave the open executor `max_input_tokens: 80000` next to `max_steps: 40`. ADR 0014 counts cache reads at
a tenth, but the free NIM endpoints report no cache reads, so every prompt token counts. On click, each step sent about
6k prompt tokens. MiniMax M3.1 Flash stopped at step 13 with E5 after 25 reads and searches. Kimi K3.1 Pro, on the
retry, stopped at step 14, in the middle of its edits. Each stop then cost a handoff, a restart and an advisor call,
and in the hybrid profile those lead toward a frontier run.

**Decision.** `max_input_tokens: 240000` for `open_budget` and for R9's budget: about 40 steps at 6k tokens. The dollar
cap (USD 0.15) still limits paid open endpoints.

## D5: The response cache keeps only answers that parse
Intake's model (Nemotron 3.5 Lightning) put an unescaped quote inside the JSON `summary`, so the reply did not parse.
It made the same mistake on the retry, and the turn fell back to the default route. The response cache (ADR 0010)
stores an answer before the caller validates it. The rerun of the same task was therefore answered from the cache
with the same two broken replies, in 0 ms, with no model call, and would have been for 24 hours.

**Decision.** `LlmRequest.cache_check`: the client stores an answer, and reuses a stored one, only when the check
returns True. Schema calls (intake and the other utility calls with a schema) pass `parses_as(schema)`. A bad entry
already in the cache is skipped and then overwritten by a valid answer. Code: `llm/client.py`,
`agent/session_turn.py`.

## Consequences
- A project that configures mypy without installing it gets no typecheck stage. It can add one with
  `.agent/agent.yaml` or the project settings.
- A model without the exemption that needs more than 180 s before its first byte (a very long prompt on a slow host)
  is skipped for that call. A healthy host sends its first chunk within a few seconds.
- A stalled host serving GPT-5.5, Gemini or Claude still costs up to 600 s per attempt. A new reasoning model that
  sends nothing while it thinks needs `supports.reasoning_effort` (or `keep_thinking_blocks`), or its calls are cut
  at 180 s.
- Not done:
  - a baseline run of the checks on the untouched repo, so that failures already there do not count against the
    agent;
  - keeping masking from editing history that a thinking block depends on.
