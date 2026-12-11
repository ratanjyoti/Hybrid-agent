# ADR 0017: Spare keys for one host

- Status: accepted (unit-tested; the three NVIDIA keys checked live)
- Date: 2026-12-11
- Changes: plan section 5.11 (rate limits and retries) and the registry's endpoint schema (`spare_key_envs`)

## Context
Every NVIDIA NIM model runs on one free key at 40 requests a minute. Live runs hit that limit often. In the ADR 0015
run, MiniMax returned six 429s. In the ADR 0016 live check, Kimi and MiniMax returned 429s, and the client waited
with backoff on the same key. The owner has two more free build.nvidia.com keys.

## Decision
- An endpoint can list spare keys: `spare_key_envs: [NVIDIA_API_KEY_2, NVIDIA_API_KEY_3]` next to `key_env`. The
  five NIM endpoints in `models.yaml` do.
- The endpoint stays one endpoint. Health, usage and the Models page are still per endpoint, so a model that is
  down (503, timeout) is parked once, not once per key.
- Each call uses the main key when it has room in its rpm budget. Otherwise it uses the first spare key that has room.
  Each key has its own Redis bucket, and the main key keeps the endpoint's existing bucket. A spare is used only when
  needed, which keeps the main key's prompt cache warm.
- When the host refuses a key, the client moves to the next key at once, with no backoff. This does not count as a
  retry.
  - A 429 rests the key for 60 s.
  - A 401/403 or "no credits" rests it for an hour.
  - When all keys are resting, the normal retry and failover rules apply.
- Errors that are not about the key keep the old rules: retry with backoff, then the next endpoint. These are 5xx,
  timeouts and stalls.
- An endpoint is usable when any of its keys is set. Key values are still only read from `.env`. Logs name the env var
  (`llm.key_switch key_env=NVIDIA_API_KEY_2`), never the value.

## Consequences
- With three keys, the NIM models get up to three times the request rate, and a 429 costs no waiting while another
  key is free.
- A 503 from an overloaded model is not helped. That is the model's capacity, not the key's. The existing move to
  the next model handles it.
- Key rest times are kept in each worker process, not shared. Another worker may try a resting key once more and then
  rest it too.
- The Models page "Test connection" still tests the main key only.
