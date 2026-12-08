# ADR 0002: Model registry after the VERIFY checks

- Status: accepted
- Date: 2026-12-08

## Context
Plan section 5.2 and Appendix C.1 list models, endpoints and prices, many marked VERIFY. M3 checked them against the
providers' own model lists and price pages (details and sources in `docs/progress.md`, M3 log). Several plan values
were wrong or unavailable, and building the LLM client exposed two behaviours the plan does not cover.

## Decision
1. **Prices.** Use the verified prices, not the plan's examples. Opus 5.5 cache read is 0.20 (plan: 0.40), Sonnet 5.5
   cache read is 0.10 (plan: 0.20), Fable 5.2 cache read is 0.20 as reported (plan: VERIFY). DeepSeek V4.1 Flash on DeepInfra is 0.20 / 0.006 / 0.60 (plan: about
   0.098 / 0.294). Cache writes are the 5-minute price. Haiku 5.5 has a long-context price above 100k prompt tokens
   (`long_context_price`).
2. **NVIDIA NIM.** `deepseek-v4.1-flash`, `glm-5.3` and `kimi-k3` are not in NIM's model list, so those NIM endpoints
   are left out. NIM does list `minimax-m3.1-flash`, `kimi-k3.1-pro`, `glm-5.3-flash`, `nemotron-3.5-lightning` and
   `nemotron-3-ultra`, so the free path stays usable.
3. **Added models.** `minimax-m3.1-flash` and `kimi-k3.1-pro` are appended to `open_executor` in `hybrid` (after the
   plan's three models), so a NIM-only setup still has an open executor. `nemotron-3-ultra` and `kimi-k3.1-pro`
   fill `open_only` roles. `minimax-m3.1-flash` is the last `ask` model.
4. **`rescue` role.** The plan lists Fable 5.2 as "frontier (rescue only)" (section 5.2) and offers "Retry with
   Fable 5.2" after two failed frontier attempts (section 5.4), but has no role binding for it. The registry adds a `rescue` role: `claude-fable-5-2` in `hybrid`, `kimi-k3.1-pro` in `open_only`.
   `rescue_only: true` keeps Fable out of every other role.
5. **OpenRouter data policy.** OpenRouter endpoints send `provider: {data_collection: deny}`, so OpenRouter only routes
   to providers that do not keep data. With that set, `data_training: false` is honest and confidential mode may use
   them.
6. **Retries.** LiteLLM's own retries are off (`num_retries=0`). For hosts that LiteLLM calls through the OpenAI SDK
   (OpenAI, NVIDIA NIM, DeepInfra), the SDK's two silent retries are also turned off with `max_retries=0` plus
   `allowed_openai_params=["max_retries"]` (without the allow-list LiteLLM 1.112.2 drops the value). The client's own
   policy (1, 2, 4, 8, 16 s with jitter, then the next endpoint) is then the only retry layer, and attempts are counted
   correctly.
7. **Inline comments in `.env`.** Docker Compose reads `KEY=   # comment` (empty value, then a comment) as the value
   `# comment`. Settings and the registry treat a value that starts with `#` as not set, and `.env.example` puts
   comments for empty values on their own line.

## Alternatives
- Keep the plan's NIM endpoints and let discovery mark them `missing`: works, but leaves a NIM-only setup without an
  open executor until an owner edits the file.
- Use LiteLLM's built-in price table: it lags (DeepSeek on DeepInfra is 0.14 / 0.42 there). The registry stays the
  source; `price_drift()` logs differences above 20 %.
- Pass a pre-built OpenAI SDK client per endpoint to control retries: more code, and LiteLLM then skips its own
  base-URL handling.

## Consequences
- `backend/config/models.yaml` records `verified_at` and the sources in its header. Prices must be re-checked when a
  provider changes them; the Models page (M8) shows `verified_at`.
- The NIM endpoints are free trial endpoints (`terms: trial`, `data_training: unknown`); confidential mode blocks them.
- The live smoke tests (`tests/live`) are still open: no provider key was set at build time.
