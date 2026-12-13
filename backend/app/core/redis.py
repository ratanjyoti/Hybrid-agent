"""Shared Redis client (pub/sub, rate limits, cancel flags)."""

from __future__ import annotations

from redis.asyncio import Redis

from app.core.settings import get_settings

_client: Redis | None = None


def get_redis() -> Redis:
    global _client
    if _client is None:
        _client = Redis.from_url(get_settings().REDIS_URL, decode_responses=True)
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def rate_limit_hit(key: str, limit: int, window_s: int) -> bool:
    """Fixed-window counter. Returns True when the limit is exceeded."""
    r = get_redis()
    count = await r.incr(key)
    if count == 1:
        await r.expire(key, window_s)
    return int(count) > limit


def push_token_key(session_id: str) -> str:
    """Redis key of a one-time git token for pushing a session's branch (read once with GETDEL by the worker)."""
    return f"push_token:{session_id}"


def import_token_key(project_id: str) -> str:
    """Redis key of a git token for a project import (the worker deletes it when the import ends, retries included)."""
    return f"import_token:{project_id}"
