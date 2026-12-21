"""Is a worker running? It may be on another machine, which can sleep or lose its network (ADR 0047)."""

from __future__ import annotations

from typing import Any

KEY = "worker:alive"
BEAT_EVERY_S = 10.0
TTL_S = 35  # three beats


async def beat(redis: Any) -> None:
    await redis.set(KEY, "1", ex=TTL_S)


async def worker_online(redis: Any) -> bool:
    return bool(await redis.exists(KEY))
