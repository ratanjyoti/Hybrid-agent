"""Redis token bucket per endpoint (plan section 5.11): capacity = rpm, refilled continuously."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.core.redis import get_redis

# KEYS[1] bucket key; ARGV: capacity, refill per second, now (s, float). Returns wait seconds (0 = took a token).
_LUA = """
local cap = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local b = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(b[1])
local ts = tonumber(b[2])
if tokens == nil then tokens = cap; ts = now end
tokens = math.min(cap, tokens + (now - ts) * rate)
local wait = 0
if tokens >= 1 then
  tokens = tokens - 1
else
  wait = (1 - tokens) / rate
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], math.ceil(cap / rate) + 60)
return tostring(wait)
"""


class RateLimitTimeout(Exception):
    pass


class TokenBucket:
    def __init__(self, redis: Any | None = None) -> None:
        self._redis = redis
        self._script: Any = None

    @property
    def redis(self) -> Any:
        if self._redis is None:
            self._redis = get_redis()
        return self._redis

    async def try_acquire(self, endpoint_id: str, rpm: int) -> float:
        """Take a token if one is available; otherwise return how long to wait (no token taken)."""
        if self._script is None:
            self._script = self.redis.register_script(_LUA)
        wait = await self._script(keys=[f"ratelimit:{endpoint_id}"], args=[rpm, rpm / 60.0, time.time()])
        return float(wait)

    async def acquire(self, endpoint_id: str, rpm: int, timeout_s: float = 120.0) -> float:
        """Wait until a request may be sent. Returns the seconds waited."""
        waited = 0.0
        while True:
            wait = await self.try_acquire(endpoint_id, rpm)
            if wait <= 0:
                return waited
            if waited + wait > timeout_s:
                raise RateLimitTimeout(f"rate limit on {endpoint_id}: would wait more than {timeout_s:.0f} s")
            await asyncio.sleep(wait)
            waited += wait
