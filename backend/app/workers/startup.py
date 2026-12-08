"""Work done once when a worker starts: remove orphan sandbox containers (plan section 6)."""

from __future__ import annotations

from sqlalchemy import select

from app.core.logging import get_logger
from app.db.models import Session
from app.db.session import get_sessionmaker
from app.sandbox.manager import get_manager

log = get_logger(__name__)


async def live_session_ids() -> set[str]:
    async with get_sessionmaker()() as db:
        rows = await db.execute(select(Session.id))
        return {r[0] for r in rows}


async def on_worker_start() -> None:
    manager = get_manager()
    if not await manager.ping():
        log.warning("worker.docker_unavailable")
        return
    try:
        removed = await manager.janitor(await live_session_ids())
        log.info("worker.sandbox_janitor", removed=len(removed))
    except Exception as exc:
        log.warning("worker.sandbox_janitor_failed", error_type=type(exc).__name__)
