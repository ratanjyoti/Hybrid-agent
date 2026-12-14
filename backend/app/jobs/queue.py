"""Postgres job queue (plan section 4.7): enqueue, claim with FOR UPDATE SKIP LOCKED, heartbeat, retry, janitor."""

from __future__ import annotations

import random
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.db.models import EvalRun, Job, Project, Session

STALE_AFTER = timedelta(seconds=120)
HEARTBEAT_EVERY_S = 20

# Kinds that are retried automatically (agent turns are not; the user resumes).
RETRYABLE_KINDS = frozenset({"import_project", "health_check", "eval_task", "delete_project_volume"})


@dataclass(frozen=True)
class ClaimedJob:
    id: str
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    session_id: str | None


async def enqueue(
    db: AsyncSession,
    kind: str,
    payload: dict[str, Any],
    *,
    idempotency_key: str | None = None,
    max_attempts: int | None = None,
    session_id: str | None = None,
    run_after: datetime | None = None,
    commit: bool = True,
) -> str:
    """Insert a job. With an idempotency key, a duplicate returns the existing job's ID."""
    attempts = max_attempts if max_attempts is not None else (3 if kind in RETRYABLE_KINDS else 1)
    values: dict[str, Any] = {
        "id": new_id(),
        "kind": kind,
        "payload": payload,
        "status": "queued",
        "attempts": 0,
        "max_attempts": attempts,
        "idempotency_key": idempotency_key,
        "session_id": session_id,
        "run_after": run_after or datetime.now(UTC),
    }
    stmt = insert(Job).values(**values)
    if idempotency_key:
        stmt = stmt.on_conflict_do_nothing(index_elements=["idempotency_key"])
    result = await db.execute(stmt.returning(Job.id))
    job_id = result.scalar_one_or_none()
    if job_id is None:
        job_id = (await db.execute(select(Job.id).where(Job.idempotency_key == idempotency_key))).scalar_one()
    if commit:
        await db.commit()
    return str(job_id)


_CLAIM_SQL = text(
    """
    UPDATE jobs SET status='running', locked_by=:w, locked_at=now(), heartbeat_at=now(), attempts=attempts+1
    WHERE id = (SELECT id FROM jobs WHERE status='queued' AND run_after<=now()
                ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
    RETURNING id, kind, payload, attempts, max_attempts, session_id
    """
)


async def claim(db: AsyncSession, worker_id: str) -> ClaimedJob | None:
    row = (await db.execute(_CLAIM_SQL, {"w": worker_id})).first()
    await db.commit()
    if row is None:
        return None
    return ClaimedJob(
        id=row.id,
        kind=row.kind,
        payload=dict(row.payload or {}),
        attempts=row.attempts,
        max_attempts=row.max_attempts,
        session_id=row.session_id,
    )


async def heartbeat(db: AsyncSession, job_id: str) -> bool:
    """Beat a running job. False when the job is no longer running (another worker's janitor interrupted it): the
    worker must then drop it, or its turn runs on beside the one a Resume starts (ADR 0033)."""
    result = await db.execute(
        update(Job).where(Job.id == job_id, Job.status == "running").values(heartbeat_at=datetime.now(UTC))
    )
    await db.commit()
    return bool(getattr(result, "rowcount", 0))


async def complete(db: AsyncSession, job_id: str) -> None:
    await db.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status="done", finished_at=datetime.now(UTC), last_error=None)
    )
    await db.commit()


def backoff_seconds(attempt: int) -> float:
    """Exponential backoff with jitter: 1, 2, 4, 8, 16 s (+/- 25 %)."""
    base: float = float(min(2 ** max(attempt - 1, 0), 16))
    return base * random.uniform(0.75, 1.25)


async def fail(db: AsyncSession, job: ClaimedJob, error: str) -> str:
    """Retry if attempts remain, otherwise mark failed. Returns the new status."""
    now = datetime.now(UTC)
    if job.attempts < job.max_attempts:
        status = "queued"
        values: dict[str, Any] = {
            "status": status,
            "last_error": error[:2000],
            "run_after": now + timedelta(seconds=backoff_seconds(job.attempts)),
            "locked_by": None,
        }
    else:
        status = "failed"
        values = {"status": status, "last_error": error[:2000], "finished_at": now}
    await db.execute(update(Job).where(Job.id == job.id).values(**values))
    await db.commit()
    return status


async def set_status(db: AsyncSession, job_id: str, status: str, error: str | None = None) -> None:
    await db.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status=status, last_error=error, finished_at=datetime.now(UTC))
    )
    await db.commit()


async def cancel_session_jobs(db: AsyncSession, session_id: str) -> int:
    result = await db.execute(
        update(Job)
        .where(Job.session_id == session_id, Job.status == "queued")
        .values(status="cancelled", finished_at=datetime.now(UTC))
    )
    await db.commit()
    return int(getattr(result, "rowcount", 0) or 0)


INTERRUPTED_REASON = "The agent was interrupted (server restart)"


async def _interrupt(db: AsyncSession, *conditions: Any, reason: str) -> list[tuple[str, str | None]]:
    rows = (
        await db.execute(
            update(Job)
            .where(Job.status == "running", *conditions)
            .values(status="interrupted", finished_at=datetime.now(UTC), last_error=reason)
            .returning(Job.id, Job.session_id, Job.kind, Job.payload)
        )
    ).all()
    # An evaluation run dies with its job: mark it failed so it does not block the next run.
    eval_ids = [str(r.payload.get("eval_run_id")) for r in rows if r.kind == "run_eval" and r.payload]
    if eval_ids:
        await db.execute(
            update(EvalRun)
            .where(EvalRun.id.in_(eval_ids), EvalRun.status.in_(["queued", "running", "cancelling"]))
            .values(status="failed")
        )
    session_ids = [r.session_id for r in rows if r.session_id]
    if eval_ids:
        # Its sessions ran in-process, with no job of their own: without this they stayed "running" for good.
        eval_projects = select(Project.id).where(Project.settings["eval_run_id"].astext.in_(eval_ids))
        session_ids += (
            await db.execute(
                select(Session.id).where(
                    Session.project_id.in_(eval_projects), Session.status.in_(["running", "waiting_approval"])
                )
            )
        ).scalars()
    if session_ids:
        await db.execute(
            update(Session)
            .where(Session.id.in_(session_ids), Session.status.in_(["running", "waiting_approval"]))
            .values(status="interrupted", status_reason=INTERRUPTED_REASON)
        )
    await db.commit()
    return [(r.id, r.session_id) for r in rows]


async def interrupt_stale(
    db: AsyncSession, now: datetime | None = None, keep: Collection[str] = ()
) -> list[tuple[str, str | None]]:
    """Mark running jobs without a heartbeat for STALE_AFTER as interrupted; their sessions become interrupted.

    `keep`: jobs whose handler runs in the caller's own process. They are alive whatever their heartbeat says: after
    the host sleeps, the wall clock jumps past STALE_AFTER before the next beat (ADR 0033)."""
    cutoff = (now or datetime.now(UTC)) - STALE_AFTER
    conditions = [Job.heartbeat_at < cutoff]
    if keep:
        conditions.append(Job.id.not_in(list(keep)))
    return await _interrupt(db, *conditions, reason="no heartbeat")


async def interrupt_worker(db: AsyncSession, worker_prefix: str) -> list[tuple[str, str | None]]:
    """Mark the running jobs of a worker (`host:` prefix at start-up, `host:pid` at shutdown) as interrupted."""
    return await _interrupt(db, Job.locked_by.startswith(worker_prefix), reason="worker restarted")


async def janitor(db: AsyncSession, now: datetime | None = None) -> list[str]:
    return [job_id for job_id, _ in await interrupt_stale(db, now)]
