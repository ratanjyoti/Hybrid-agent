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
    """Fixed-window counter. Returns True when the limit is exceeded. The count and its expiry are set in one
    transaction: a crash between them left a key that never expired, so a sign-in lock would have lasted forever."""
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, window_s, nx=True)
        count, _ = await pipe.execute()
    return int(count) > limit


async def rate_limit_clear(key: str) -> None:
    """Forget a counter, e.g. the failed sign-ins of an account after a good one."""
    await get_redis().delete(key)


def push_token_key(session_id: str) -> str:
    """Redis key of a one-time git token for pushing a session's branch (read once with GETDEL by the worker)."""
    return f"push_token:{session_id}"


def import_token_key(project_id: str) -> str:
    """Redis key of a git token for a project import (the worker deletes it when the import ends, retries included)."""
    return f"import_token:{project_id}"
