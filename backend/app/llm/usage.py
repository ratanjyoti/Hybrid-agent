"""Usage normalisation (plan section 5.11).

Every provider's usage becomes {input_uncached, cache_read, cache_write, output, reasoning}:
- cache reads come from `cache_read_input_tokens` (Anthropic, LiteLLM), `prompt_tokens_details.cached_tokens`
  (OpenAI-compatible) or `prompt_cache_hit_tokens` (DeepSeek native)
- cache writes from `cache_creation_input_tokens` or `prompt_tokens_details.cache_creation_tokens`
- when the endpoint's `prompt_includes_cache` is true, cache tokens are subtracted from the prompt count
- reasoning tokens are part of the completion count on every provider LiteLLM supports; they are split out so the
  UI can show them, and priced at the output price
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TokenUsage:
    input_uncached: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0  # visible output, without reasoning
    reasoning: int = 0

    @property
    def prompt_total(self) -> int:
        return self.input_uncached + self.cache_read + self.cache_write

    @property
    def output_total(self) -> int:
        return self.output + self.reasoning

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            self.input_uncached + other.input_uncached,
            self.cache_read + other.cache_read,
            self.cache_write + other.cache_write,
            self.output + other.output,
            self.reasoning + other.reasoning,
        )


def _as_dict(obj: Any) -> dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, Mapping):
        return dict(obj)
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        data = dump()
        if isinstance(data, dict):
            # LiteLLM keeps some fields as private attributes; read them too.
            for name in ("cache_read_input_tokens", "cache_creation_input_tokens"):
                if data.get(name) is None and getattr(obj, f"_{name}", None) is not None:
                    data[name] = getattr(obj, f"_{name}")
            return data
    return {
        k: getattr(obj, k) for k in dir(obj) if not k.startswith("__") and not callable(getattr(obj, k, None))
    }


def _int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def normalize_usage(usage: Any, *, prompt_includes_cache: bool = True) -> TokenUsage:
    u = _as_dict(usage)
    ptd = _as_dict(u.get("prompt_tokens_details"))
    ctd = _as_dict(u.get("completion_tokens_details"))
    prompt = _int(u.get("prompt_tokens", u.get("input_tokens")))
    completion = _int(u.get("completion_tokens", u.get("output_tokens")))
    cache_read = (
        _int(u.get("cache_read_input_tokens"))
        or _int(ptd.get("cached_tokens"))
        or _int(u.get("prompt_cache_hit_tokens"))
    )
    cache_write = (
        _int(u.get("cache_creation_input_tokens"))
        or _int(ptd.get("cache_creation_tokens"))
        or _int(ptd.get("cache_write_tokens"))
    )
    reasoning = _int(ctd.get("reasoning_tokens")) or _int(u.get("reasoning_tokens"))
    reasoning = min(reasoning, completion)
    uncached = max(prompt - cache_read - cache_write, 0) if prompt_includes_cache else prompt
    return TokenUsage(
        input_uncached=uncached,
        cache_read=cache_read,
        cache_write=cache_write,
        output=completion - reasoning,
        reasoning=reasoning,
    )
