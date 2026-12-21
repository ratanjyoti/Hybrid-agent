"""Token estimates before a call (ADR 0010).

The provider's usage after a call is the truth (`app/llm/usage.py`). Before a call the loop needs an estimate to
decide on compaction (plan 5.7) and escalation (E6).

- Counting uses LiteLLM's bundled tokenizer (offline, no download), not `characters / 4`: on code, characters / 4
  undercounts by about 20 %.
- Each model's tokenizer differs from the bundled one, so a run keeps a correction factor: after every call it
  compares the estimate for the messages it sent with the prompt tokens the provider reported, and moves the
  factor towards that ratio. The next estimates use it.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from app.core.logging import get_logger
from app.registry.registry import get_registry

log = get_logger(__name__)

CHARS_PER_TOKEN = 4  # fallback when the tokenizer is not available
CHARS_PER_TOKEN_CODE = 3.3  # when LiteLLM is left out to save memory (ADR 0048)
MIN_FACTOR, MAX_FACTOR = 0.5, 2.0
SMOOTHING = 0.5  # weight of the newest observation
MESSAGE_OVERHEAD = 4  # role and separators per message, roughly what chat templates add
MIN_OBSERVED_PROMPT = 200  # tiny prompts are dominated by the overhead: they do not move the factor


def _litellm_in_use() -> bool:
    """False when no model is called through LiteLLM: its tokenizer is then not worth loading 245 MB for."""
    return any(ep.client == "litellm" and not ep.is_fake for _, _, ep in get_registry().all_endpoints())


@lru_cache(maxsize=4096)
def count_text(text: str) -> int:
    """Tokens in `text` with the bundled tokenizer, or characters / 4 when it cannot be used. Cached: a run counts
    the same earlier messages again before every call."""
    if not text:
        return 0
    if not _litellm_in_use():
        return round(len(text) / CHARS_PER_TOKEN_CODE)
    try:
        import litellm

        return int(litellm.token_counter(text=text))
    except Exception as exc:  # the estimate must never break a run
        log.debug("tokens.counter_failed", error_type=type(exc).__name__)
        return len(text) // CHARS_PER_TOKEN


def _message_text(m: dict[str, Any]) -> str:
    parts: list[str] = []
    content = m.get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or ""))
    for call in m.get("tool_calls") or []:
        fn = call.get("function") or {}
        parts.append(str(fn.get("name") or ""))
        parts.append(str(fn.get("arguments") or ""))
    for key in ("reasoning_content",):
        if m.get(key):
            parts.append(str(m[key]))
    return "\n".join(p for p in parts if p)


def count_messages(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    total = sum(count_text(_message_text(m)) + MESSAGE_OVERHEAD for m in messages)
    if tools:
        total += count_text(json.dumps(tools, sort_keys=True))
    return total


class TokenEstimator:
    """Per-run estimate with a correction factor learnt from the provider's reported prompt tokens."""

    def __init__(self, factor: float = 1.0) -> None:
        self.factor = factor
        self.observations = 0

    def messages(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
        return round(count_messages(messages, tools) * self.factor)

    def text(self, text: str) -> int:
        return round((count_text(text) + MESSAGE_OVERHEAD) * self.factor)

    def observe(self, raw_estimate: int, reported_prompt_tokens: int) -> None:
        """`raw_estimate`: count_messages() of what was sent, before the factor. `reported_prompt_tokens`: the
        provider's prompt total (uncached + cache read + cache write)."""
        if raw_estimate <= 0 or reported_prompt_tokens < MIN_OBSERVED_PROMPT:
            return
        ratio = min(MAX_FACTOR, max(MIN_FACTOR, reported_prompt_tokens / raw_estimate))
        if self.observations == 0:
            self.factor = ratio
        else:
            self.factor = SMOOTHING * ratio + (1 - SMOOTHING) * self.factor
        self.observations += 1
