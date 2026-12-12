# ADR 0022: A local model through LM Studio

- Status: accepted
- Date: 2026-12-12

## Context
The owner runs LM Studio on the laptop that hosts the stack and asked to use it (2026-12-12). The NVIDIA free tier
answers the small roles, but it rate-limits (429) and is sometimes unavailable (503), most of all when several
sessions or evaluation runs share the three keys. ADR 0010 added a local slot for Ollama only (`ollama_chat/`), and
LM Studio speaks the OpenAI API, not Ollama's.

The laptop has an RTX 2050 with 4 GB of video memory and 16 GB of RAM shared with Docker. A model that fits there is
too weak to plan or write code over 40 tool-calling steps, so a local model only takes the small jobs.

## Decision
1. **A new model `lmstudio-local`** in `models.yaml`: LiteLLM's `lm_studio/` provider, tier `small`, price 0, base
   URL from `LMSTUDIO_API_BASE` (for example `http://host.docker.internal:1234/v1`). Like Ollama, the URL is the
   endpoint's "key": the endpoint is skipped while it is empty. `LMSTUDIO_API_BASE` joins `PROVIDER_KEY_ENVS`; it is
   not editable on the Settings page, like `OLLAMA_API_BASE`.
2. **The model is Qwen3 4B Instruct 2507** (lmstudio-community GGUF, Q4_K_M; API id `qwen3-4b-instruct-2507`, as
   LM Studio lists it once downloaded). It is tagged for tool use in LM Studio's catalog,
   its 4-bit build (about 2.5 GB) fits in 4 GB of video memory, and it answers without a thinking phase, which suits
   the short intake, title and judge calls. Qwen3.5-4B is newer but reasons by default, so each call waits for hidden
   reasoning first, and LM Studio does not tag it for tool use.
3. **Bindings:** `lmstudio-local` comes right after `ollama-local` wherever that is listed (`intake`, `small`,
   `judge` in hybrid and open_only). Ollama stays first when both are set. It is never bound to an executor, planner
   or reviewer role.
4. **No hidden SDK retries:** LiteLLM calls LM Studio through the OpenAI SDK, so `lm_studio` joins
   `OPENAI_SDK_PROVIDERS` and gets `max_retries=0`. The client does its own retrying, as for NIM and DeepInfra.
5. **Context length is set in LM Studio, not by the app.** LM Studio loads a model on first use with that model's
   saved load settings; on the owner's laptop it loaded at 8192 tokens. That is enough: over a week of use, intake
   prompts were at most 1,075 tokens and small-role prompts at most 3,301. A 32k context would need about 4.7 GB for
   the KV cache of Qwen3 4B alone, more than the GPU has. A longer prompt (a compaction summary) gets HTTP 400 "The
   number of tokens to keep from the initial prompt is greater than the context length". LiteLLM reports that only
   as "Error code: 400", so the client reads the HTTP body as well, classifies it as a context error, and for a local
   endpoint (one with `api_base_env`) moves on to the next model instead of failing the call. Hosted endpoints keep
   the old behaviour (a context error ends the call).

## Consequences
- With LM Studio running, judge calls, chat titles and summaries cost no NVIDIA requests. Intake uses the local
  model only where the owner's routing lists it.
- The model id is fixed in `models.yaml`. Another model needs `litellm_model` changed to its LM Studio API id.
- If LM Studio is closed, its calls fail fast (connection refused) and the router moves to the next model; the
  health store marks the endpoint unhealthy for a while, as for any endpoint.
- Verified on 2026-12-12 with LiteLLM 1.112.2 and LM Studio on the owner's laptop: plain and streamed calls and a
  streamed tool call work through `lm_studio/` (tested with llama-3.2-3b-instruct, the model then installed).
  Tests: `test_token_optimisation.py::test_lmstudio_*`, `test_ollama_comes_before_lmstudio_when_both_are_set`,
  `test_classify_error.py::test_lmstudio_context_overflow_is_a_context_error`.
- Live check with qwen3-4b-instruct-2507 (2026-12-12): plain reply, streamed tool call (1.0 s once loaded; the
  first call loads the model, about 13 s), and a 39.6k-token prompt rejected at the 8192 context as above.
