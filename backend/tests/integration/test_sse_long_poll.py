"""Long-poll mode for the events stream (ADR 0019): each response ends soon after it has sent events, or after
SSE_LONG_POLL_S idle seconds, so a proxy that holds a response until it ends (a Cloudflare quick tunnel) still
delivers events. The client asks again from its last seq, so nothing is lost."""

from __future__ import annotations

import asyncio
import contextlib
import time

from app.api.sessions import event_stream
from app.events.writer import EventWriter
from tests.integration.test_session_flow import Stack, create_session, events_of, is_status, read_sse


async def collect(session_id: str, after: int, long_poll_s: float) -> tuple[list[int], float]:
    """Run one events response to its end; returns the seqs it sent and how long it stayed open."""
    t0 = time.monotonic()
    seqs: list[int] = []
    async for chunk in event_stream(session_id, after, long_poll_s=long_poll_s):
        if chunk.startswith("id: "):
            seqs.append(int(chunk.split("\n", 1)[0][4:]))
    return seqs, time.monotonic() - t0


async def test_long_poll_ends_after_replay_and_idle_then_delivers_live_events(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:turn_build] add(2, 3) returns -1, fix it")
    await read_sse(stack.http, sid, is_status("idle"))
    stored = [e.seq for e in await events_of(sid)]

    # The replay comes in one response that ends soon after, not at the 20 s limit.
    seqs, took = await collect(sid, 0, long_poll_s=20.0)
    assert seqs == stored
    assert took < 5.0

    # Nothing new: the response stays open until the limit, then ends empty.
    seqs, took = await collect(sid, stored[-1], long_poll_s=1.0)
    assert seqs == []
    assert 0.8 <= took < 3.0

    # A live event ends a waiting response early, and the next response picks up from it.
    async def emit_later() -> int:
        await asyncio.sleep(0.5)
        return await EventWriter(sid).emit(
            "cost.updated", {"session_cost_usd": "0", "est_frontier_cost_usd": "0"}
        )

    task = asyncio.create_task(emit_later())
    seqs, took = await collect(sid, stored[-1], long_poll_s=20.0)
    new_seq = await task
    assert seqs == [new_seq] == [stored[-1] + 1]
    assert took < 5.0


async def test_default_is_one_open_stream(stack: Stack) -> None:
    """With long-poll off the response does not end by itself (the plan 4.6 behaviour)."""
    sid = await create_session(stack, "[fake:turn_build] add(2, 3) returns -1, fix it")
    await read_sse(stack.http, sid, is_status("idle"))

    async def drain() -> None:
        async for _ in event_stream(sid, 0):
            pass

    task = asyncio.create_task(drain())
    await asyncio.sleep(1.5)
    assert not task.done()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
