"""Exact-match response cache (ADR 0010).

Only for one-shot calls that ask for it (`LlmRequest.cacheable`): intake classification, session titles and the
"approaches tried" summary. Agent steps are never cached: the sandbox changes between steps, and a stored reply
could repeat an old tool call. Demo-mode (fake) endpoints are never cached either, so test scripts stay exact.

The key covers everything that decides the answer: the chosen model, the role, the messages, the tools and the
output limit. A hit costs nothing and is stored in `llm_calls` with status `cached` and zero tokens.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Protocol

from app.core.logging import get_logger

log = get_logger(__name__)

KEY_PREFIX = "llmcache:v1:"


class ResponseCache(Protocol):
    async def get(self, key: str) -> dict[str, Any] | None: ...
    async def set(self, key: str, value: dict[str, Any], ttl_s: int) -> None: ...


def cache_key(
    *,
    model_key: str,
    role: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    max_tokens: int | None,
) -> str:
    body = json.dumps(
        {"model": model_key, "role": role, "messages": messages, "tools": tools, "max_tokens": max_tokens},
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )
    return KEY_PREFIX + hashlib.sha256(body.encode("utf-8")).hexdigest()


class MemoryResponseCache:
    """In-process cache (tests)."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[float, dict[str, Any]]] = {}

    async def get(self, key: str) -> dict[str, Any] | None:
        item = self.items.get(key)
        if item is None:
            return None
        expires, value = item
        if expires < time.monotonic():
            self.items.pop(key, None)
            return None
        return value

    async def set(self, key: str, value: dict[str, Any], ttl_s: int) -> None:
        self.items[key] = (time.monotonic() + ttl_s, value)


class RedisResponseCache:
    """Shared by the api and every worker. Redis errors only turn the cache off for that call."""

    async def get(self, key: str) -> dict[str, Any] | None:
        from app.core.redis import get_redis

        try:
            raw = await get_redis().get(key)
        except Exception as exc:
            log.warning("llm_cache.get_failed", error_type=type(exc).__name__)
            return None
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    async def set(self, key: str, value: dict[str, Any], ttl_s: int) -> None:
        from app.core.redis import get_redis

        try:
            await get_redis().set(key, json.dumps(value), ex=ttl_s)
        except Exception as exc:
            log.warning("llm_cache.set_failed", error_type=type(exc).__name__)
