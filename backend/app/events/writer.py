"""Event writer (plan section 4.6).

Every event is stored in `events` with the next per-session `seq` (taken from `sessions.last_seq` in the same
transaction) and then published on the Redis channel `session:<id>` as `{"seq", "type", "payload"}`. The SSE endpoint
(M5) replays from the table and follows the channel.

Text deltas and tool output are coalesced (250 ms or 400 characters for text, 4 kB for output) before they are stored.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.db.models import Event
from app.db.models import Session as SessionRow

log = get_logger(__name__)

# Required payload fields per event type (plan 4.6). Extra fields are allowed.
EVENT_FIELDS: dict[str, tuple[str, ...]] = {
    "message.created": ("message_id", "role", "content"),
    "message.delta": ("message_id", "run_id", "text"),
    "message.completed": ("message_id", "run_id", "text", "model_id"),
    "run.started": ("run_id", "role", "tier", "model_id", "task_id"),
    "run.completed": ("run_id", "role", "tier", "model_id", "task_id", "outcome"),
    "routing.decision": ("task_id", "rule_id", "role", "model_id", "reason", "budget"),
    "escalation": ("task_id", "trigger", "from_model", "to_model", "reason"),
    "tool.started": ("run_id", "call_id", "tool", "args_summary"),
    "tool.output": ("call_id", "chunk"),
    "tool.completed": ("call_id", "status", "exit_code", "summary", "duration_ms"),
    "file.changed": ("path", "change", "additions", "deletions"),
    "todo.updated": ("run_id", "items"),  # not in the plan's table; see ADR 0003
    "plan.proposed": ("plan_id", "title", "summary", "tasks"),
    "plan.decided": ("plan_id", "status"),
    "approval.requested": ("approval_id", "kind", "payload", "status"),
    "approval.decided": ("approval_id", "kind", "payload", "status"),
    "task.status": ("task_id", "seq", "title", "status", "model_id", "attempts", "cost_usd"),
    "task.assessment": ("task_id", "attempt", "progress", "action", "trigger", "reason"),  # ADR 0012
    "verification.started": ("task_id", "stage", "status"),
    "verification.completed": ("task_id", "stage", "status", "failing_tests", "excerpt"),
    "cost.updated": ("session_cost_usd", "est_frontier_cost_usd"),
    "session.status": ("status", "reason"),
    "session.summary": ("changed_files", "tests", "cost_usd", "model_mix", "next_actions"),
    "session.project": (
        "project_id",
        "project_name",
        "reason",
    ),  # ADR 0038: the session got its own new project
    "error": ("code", "message", "retryable"),
}

TEXT_FLUSH_S = 0.25
TEXT_FLUSH_CHARS = 400
OUTPUT_CHUNK_BYTES = 4096


class EventContractError(ValueError):
    pass


def check_contract(event_type: str, payload: dict[str, Any]) -> None:
    fields = EVENT_FIELDS.get(event_type)
    if fields is None:
        raise EventContractError(f"unknown event type {event_type!r}")
    missing = [f for f in fields if f not in payload]
    if missing:
        raise EventContractError(f"{event_type} is missing {', '.join(missing)}")


def jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [jsonable(v) for v in value]
    return value


def channel(session_id: str) -> str:
    return f"session:{session_id}"


@dataclass(frozen=True)
class EmittedEvent:
    seq: int
    type: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class StagedEvent:
    seq: int
    type: str
    payload: Any


class EventSink(Protocol):
    async def emit(self, event_type: str, payload: dict[str, Any]) -> int: ...


class EventWriter:
    """Writes the events of one session. Emits are serialised, so `seq` order equals publish order."""

    def __init__(
        self,
        session_id: str,
        *,
        sessionmaker: async_sessionmaker[AsyncSession] | None = None,
        redis: Any | None = None,
    ) -> None:
        self.session_id = session_id
        self._sessionmaker = sessionmaker
        self._redis = redis
        self._lock = asyncio.Lock()

    @property
    def sessionmaker(self) -> async_sessionmaker[AsyncSession]:
        if self._sessionmaker is None:
            from app.db.session import get_sessionmaker

            self._sessionmaker = get_sessionmaker()
        return self._sessionmaker

    @property
    def redis(self) -> Any:
        if self._redis is None:
            from app.core.redis import get_redis

            self._redis = get_redis()
        return self._redis

    async def stage(self, db: AsyncSession, event_type: str, payload: dict[str, Any]) -> StagedEvent:
        """Add the event to the caller's transaction (commit, then `publish`). Used when the event must commit
        together with other rows, such as the user message and its job."""
        check_contract(event_type, payload)
        data = jsonable(payload)
        seq = (
            await db.execute(
                update(SessionRow)
                .where(SessionRow.id == self.session_id)
                .values(last_seq=SessionRow.last_seq + 1)
                .returning(SessionRow.last_seq)
            )
        ).scalar_one()
        db.add(Event(session_id=self.session_id, seq=seq, type=event_type, payload=data))
        return StagedEvent(int(seq), event_type, data)

    async def publish(self, event: StagedEvent) -> None:
        try:
            await self.redis.publish(
                channel(self.session_id),
                json.dumps(
                    {"seq": event.seq, "type": event.type, "payload": event.payload}, separators=(",", ":")
                ),
            )
        except Exception as exc:  # the table is the source of truth; SSE replays from it
            log.warning("events.publish_failed", session_id=self.session_id, error_type=type(exc).__name__)

    async def emit(self, event_type: str, payload: dict[str, Any]) -> int:
        async with self._lock:
            async with self.sessionmaker() as db:
                staged = await self.stage(db, event_type, payload)
                await db.commit()
            await self.publish(staged)
        return staged.seq


class MemoryEventSink:
    """Collects events in memory (unit tests). Checks the contract like the real writer."""

    def __init__(self) -> None:
        self.events: list[EmittedEvent] = []

    async def emit(self, event_type: str, payload: dict[str, Any]) -> int:
        check_contract(event_type, payload)
        self.events.append(EmittedEvent(len(self.events) + 1, event_type, jsonable(payload)))
        return len(self.events)

    def types(self) -> list[str]:
        return [e.type for e in self.events]


class Coalescer:
    """Buffers small pieces and flushes them after `interval_s` or when `max_chars` is reached."""

    def __init__(
        self,
        flush: Callable[[str], Awaitable[None]],
        *,
        interval_s: float = TEXT_FLUSH_S,
        max_chars: int = TEXT_FLUSH_CHARS,
    ) -> None:
        self._flush_cb = flush
        self.interval_s = interval_s
        self.max_chars = max_chars
        self._parts: list[str] = []
        self._size = 0
        self._timer: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def add(self, text: str) -> None:
        if not text:
            return
        self._parts.append(text)
        self._size += len(text)
        if self._size >= self.max_chars:
            await self.flush()
        elif self._timer is None or self._timer.done():
            self._timer = asyncio.create_task(self._later())

    async def _later(self) -> None:
        await asyncio.sleep(self.interval_s)
        # From here on this task is flushing, not waiting: flush() must wait for it (the lock), not cancel it. A
        # cancel during the emit lost that text, because the buffer was already cleared.
        if self._timer is asyncio.current_task():
            self._timer = None
        await self._flush_buffer()

    async def flush(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None and not timer.done() and timer is not asyncio.current_task():
            timer.cancel()
        await self._flush_buffer()

    async def _flush_buffer(self) -> None:
        async with self._lock:
            if not self._parts:
                return
            text = "".join(self._parts)
            self._parts.clear()
            self._size = 0
            await self._flush_cb(text)


def split_utf8(text: str, max_bytes: int = OUTPUT_CHUNK_BYTES) -> list[str]:
    """Split text into pieces of at most `max_bytes` UTF-8 bytes without breaking characters."""
    out: list[str] = []
    piece: list[str] = []
    size = 0
    for ch in text:
        n = len(ch.encode("utf-8"))
        if size + n > max_bytes and piece:
            out.append("".join(piece))
            piece, size = [], 0
        piece.append(ch)
        size += n
    if piece:
        out.append("".join(piece))
    return out
