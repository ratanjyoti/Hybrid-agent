"""Session control shared by the API and the worker: stop requests and approvals (plan 4.3, FR-S4, FR-B4).

Stop: the API sets the Redis key `cancel:<session_id>` (so a turn that starts later still sees it) and publishes on
the channel of the same name. The worker's `CancelWatcher` sets the turn's cancel event; the executor loop and the
running command react to it (the model stream is cancelled and the command is killed), well within 2 s.

Approvals: the worker writes an `approvals` row, emits `approval.requested`, sets the session to `waiting_approval`
and polls the row until the API decides it. "Allow for this session" approves the same command for later calls.
The executor's question to the user (ADR 0053, kind `question`) waits the same way; the answer is in the payload.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.clarify import CLARIFY_KIND, QUESTION_KIND, QUESTION_REASON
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


async def expire_clarify(db: AsyncSession, session_id: str) -> list[Approval]:
    """Expire the session's open question from before the work (ADR 0053), e.g. on Stop. The caller commits and then
    emits `approval.decided` for each row returned."""
    rows = list(
        (
            await db.execute(
                select(Approval).where(
                    Approval.session_id == session_id,
                    Approval.kind == CLARIFY_KIND,
                    Approval.status == "pending",
                )
            )
        ).scalars()
    )
    for row in rows:
        row.status, row.decided_at = "expired", datetime.now(UTC)
    return rows


class ApprovalGate:
    """The runtime's approval hook for one turn (plan 12: policy "ask" commands), and the executor's question to the
    user (ADR 0053). `on_wait` gets the seconds spent waiting, which the task's time limit leaves out."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        events: EventSink,
        session_id: str,
        cancel: asyncio.Event,
        poll_s: float = APPROVAL_POLL_S,
        on_wait: Callable[[float], None] | None = None,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.events = events
        self.session_id = session_id
        self.cancel = cancel
        self.poll_s = poll_s
        self.on_wait = on_wait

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
        status, _ = await self._request(kind, payload)
        return status == "allowed"

    async def ask(self, question: str, task_id: str | None) -> tuple[str, str]:
        """The executor's question (ADR 0053): (status, answer). allowed: the user answered; denied: the user left it
        to the agent; pending: stopped while waiting."""
        payload = {"question": question, "task_id": task_id, "reason": QUESTION_REASON}
        status, approval_id = await self._request(QUESTION_KIND, payload)
        if status != "allowed":
            return status, ""
        async with self.sessionmaker() as db:
            row = await db.get(Approval, approval_id)
            answer = str((row.payload or {}).get("answer") or "") if row is not None else ""
        return status, answer.strip()

    async def _request(self, kind: str, payload: dict[str, Any]) -> tuple[str, str]:
        """Write the approval and wait for the decision: (status, approval id). On a stop while waiting the status is
        "pending" and the approval is expired."""
        async with self.sessionmaker() as db:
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
        started = time.monotonic()
        try:
            status = await self._wait(approval_id)
        finally:
            if self.on_wait is not None:
                self.on_wait(time.monotonic() - started)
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
            return status, approval_id
        await set_session_status(self.sessionmaker, self.events, self.session_id, "running")
        return status, approval_id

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
