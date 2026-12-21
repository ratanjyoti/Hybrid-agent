"""Request/reply from the API to the worker over Redis (ADR 0005).

The API has no Docker socket (plan 4.1), so reads and small writes in a session sandbox (file tree, file view and save,
changes, revert, undo, merge) go to the worker:

- the API pushes `{"id", "op", "args"}` onto the list `rpc:requests` and waits (BLPOP) on `rpc:reply:<id>`;
- a worker pops the request, runs the op, and pushes `{"ok": true, "result": ...}` or
  `{"ok": false, "status", "code", "message", "details"}` onto the reply list, which expires after a minute.

Requests carry a deadline; a worker skips requests whose caller has given up. If no worker answers in time the API
returns 503 `worker_unavailable`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from app.core.errors import AppError
from app.core.ids import new_id
from app.core.logging import get_logger

log = get_logger(__name__)

REQUESTS = "rpc:requests"
REPLY_TTL_S = 60
DEFAULT_TIMEOUT_S = 30.0
MAX_CONCURRENT = 8
# redis-py drops a connection that is silent for 5 s (its default socket_timeout), so a longer wait goes in steps. In
# one step, every operation that took over 5 s (a push, a merge, a stopped worker) ended in a 500 (ADR 0047).
BLOCK_S = 3.0


class RpcError(Exception):
    """An op failed in a way the caller should see (mapped to an HTTP error by the API)."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def reply_key(request_id: str) -> str:
    return f"rpc:reply:{request_id}"


async def call(redis: Any, op: str, args: dict[str, Any], *, timeout_s: float = DEFAULT_TIMEOUT_S) -> Any:
    """Run `op` in a worker and return its result; raises AppError on failure or timeout."""
    request_id = new_id()
    body = {"id": request_id, "op": op, "args": args, "deadline": time.time() + timeout_s}
    await redis.lpush(REQUESTS, json.dumps(body, separators=(",", ":")))
    until = time.monotonic() + timeout_s
    popped = None
    while popped is None and (left := until - time.monotonic()) > 0:
        # At least 0.1 s: Redis reads a timeout of 0 as "wait for ever".
        popped = await redis.blpop([reply_key(request_id)], timeout=max(0.1, min(left, BLOCK_S)))
    if popped is None:
        raise AppError(503, "worker_unavailable", "The worker did not answer in time. Is it running?")
    reply = json.loads(popped[1])
    if reply.get("ok"):
        return reply.get("result")
    raise AppError(
        int(reply.get("status", 500)),
        str(reply.get("code", "worker_error")),
        str(reply.get("message", "The worker could not do this")),
        reply.get("details") or {},
    )


Op = Callable[[dict[str, Any]], Awaitable[Any]]


async def _handle(redis: Any, raw: str, ops: Mapping[str, Op]) -> None:
    try:
        req = json.loads(raw)
        request_id = str(req["id"])
    except (ValueError, KeyError, TypeError):
        log.warning("rpc.bad_request")
        return
    if float(req.get("deadline", 0)) < time.time():
        return  # the caller has given up
    op = ops.get(str(req.get("op")))
    reply: dict[str, Any]
    if op is None:
        reply = {
            "ok": False,
            "status": 400,
            "code": "unknown_op",
            "message": f"Unknown operation {req.get('op')}",
        }
    else:
        try:
            reply = {"ok": True, "result": await op(dict(req.get("args") or {}))}
        except RpcError as exc:
            reply = {
                "ok": False,
                "status": exc.status,
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
        except Exception as exc:
            log.exception("rpc.op_failed", op=req.get("op"))
            reply = {
                "ok": False,
                "status": 500,
                "code": "worker_error",
                "message": f"The operation failed ({type(exc).__name__})",
            }
    key = reply_key(request_id)
    await redis.rpush(key, json.dumps(reply, separators=(",", ":"), default=str))
    await redis.expire(key, REPLY_TTL_S)


async def serve(redis: Any, ops: Mapping[str, Op], stop: asyncio.Event) -> None:
    """Worker side: pop requests and run them concurrently (at most MAX_CONCURRENT at once)."""
    gate = asyncio.Semaphore(MAX_CONCURRENT)
    running: set[asyncio.Task[None]] = set()

    async def _run(raw: str) -> None:
        async with gate:
            await _handle(redis, raw, ops)

    while not stop.is_set():
        try:
            popped = await redis.blpop([REQUESTS], timeout=1)
        except Exception as exc:
            log.warning("rpc.pop_failed", error_type=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=1)
            continue
        if popped is None:
            continue
        task = asyncio.create_task(_run(popped[1]))
        running.add(task)
        task.add_done_callback(running.discard)
    for task in list(running):
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, timeout=10)
