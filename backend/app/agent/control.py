"""Session control shared by the API and the worker: stop requests and approvals (plan 4.3, FR-S4, FR-B4).

Stop: the API sets the Redis key `cancel:<session_id>` (so a turn that starts later still sees it) and publishes on
the channel of the same name. The worker's `CancelWatcher` sets the turn's cancel event; the executor loop and the
running command react to it (the model stream is cancelled and the command is killed), well within 2 s.

Approvals: the worker writes an `approvals` row, emits `approval.requested`, sets the session to `waiting_approval`
and polls the row until the API decides it. "Allow for this session" approves the same command for later calls.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.db.models import Approval
from app.db.models import Session as SessionRow
from app.events.writer import EventSink

log = get_logger(__name__)

CANCEL_TTL_S = 3600
APPROVAL_POLL_S = 0.5


def cancel_key(session_id: str) -> str:
    return f"cancel:{session_id}"


async def request_stop(redis: Any, session_id: str) -> None:
    await redis.set(cancel_key(session_id), "1", ex=CANCEL_TTL_S)
    await redis.publish(cancel_key(session_id), "stop")


async def clear_stop(redis: Any, session_id: str) -> None:
    await redis.delete(cancel_key(session_id))


class CancelWatcher:
    """Sets `event` when a stop is requested for the session (key already set, or a message on the channel)."""

    def __init__(self, redis: Any, session_id: str, event: asyncio.Event) -> None:
        self.redis = redis
        self.session_id = session_id
        self.event = event
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> CancelWatcher:
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(cancel_key(self.session_id))
        if await self.redis.get(cancel_key(self.session_id)):
            self.event.set()
        self._task = asyncio.create_task(self._listen(pubsub))
        return self

    async def _listen(self, pubsub: Any) -> None:
        try:
            while not self.event.is_set():
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg is not None:
                    log.info("session.stop_requested", session_id=self.session_id)
                    self.event.set()
        except Exception as exc:  # Redis trouble: fall back to polling the key
            log.warning("session.cancel_watch_failed", error_type=type(exc).__name__)
            while not self.event.is_set():
                with contextlib.suppress(Exception):
                    if await self.redis.get(cancel_key(self.session_id)):
                        self.event.set()
                        break
                await asyncio.sleep(0.5)
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe()
                await pubsub.aclose()

    async def __aexit__(self, *exc: object) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


async def set_session_status(
    sessionmaker: async_sessionmaker[AsyncSession],
    events: EventSink,
    session_id: str,
    status: str,
    reason: str | None = None,
) -> None:
    async with sessionmaker() as db:
        await db.execute(
            update(SessionRow)
            .where(SessionRow.id == session_id)
            .values(status=status, status_reason=reason, updated_at=datetime.now(UTC))
        )
        await db.commit()
    await events.emit("session.status", {"status": status, "reason": reason})


class ApprovalGate:
    """The runtime's approval hook for one turn (plan 12: policy "ask" commands)."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        events: EventSink,
        session_id: str,
        cancel: asyncio.Event,
        poll_s: float = APPROVAL_POLL_S,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.events = events
        self.session_id = session_id
        self.cancel = cancel
        self.poll_s = poll_s

    async def _allowed_for_session(self, db: AsyncSession, kind: str, payload: dict[str, Any]) -> bool:
        rows = (
            await db.execute(
                select(Approval.payload).where(
                    Approval.session_id == self.session_id,
                    Approval.kind == kind,
                    Approval.status == "allowed",
                    Approval.scope == "session",
                )
            )
        ).scalars()
        return any(p.get("command") == payload.get("command") for p in rows)

    async def __call__(self, kind: str, payload: dict[str, Any]) -> bool:
        async with self.sessionmaker() as db:
            if await self._allowed_for_session(db, kind, payload):
                return True
            approval = Approval(session_id=self.session_id, kind=kind, payload=payload, status="pending")
            db.add(approval)
            await db.commit()
            approval_id = approval.id
        await self.events.emit(
            "approval.requested",
            {"approval_id": approval_id, "kind": kind, "payload": payload, "status": "pending"},
        )
        await set_session_status(
            self.sessionmaker, self.events, self.session_id, "waiting_approval", payload.get("reason")
        )
        status = await self._wait(approval_id)
        if status == "pending":  # stopped while waiting
            async with self.sessionmaker() as db:
                await db.execute(
                    update(Approval)
                    .where(Approval.id == approval_id, Approval.status == "pending")
                    .values(status="expired", decided_at=datetime.now(UTC))
                )
                await db.commit()
            await self.events.emit(
                "approval.decided",
                {"approval_id": approval_id, "kind": kind, "payload": payload, "status": "expired"},
            )
            return False
        await set_session_status(self.sessionmaker, self.events, self.session_id, "running")
        return status == "allowed"

    async def _wait(self, approval_id: str) -> str:
        while not self.cancel.is_set():
            async with self.sessionmaker() as db:
                status = (
                    await db.execute(select(Approval.status).where(Approval.id == approval_id))
                ).scalar_one_or_none()
            if status is None:
                return "denied"
            if status != "pending":
                return str(status)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.cancel.wait(), timeout=self.poll_s)
        return "pending"
