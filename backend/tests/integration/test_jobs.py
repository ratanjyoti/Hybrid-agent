"""Job queue: no double claim under 20 concurrent claimers, retries, janitor, idempotency."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, Project, Session, User
from app.db.session import get_sessionmaker
from app.jobs import queue

pytestmark = pytest.mark.integration


async def test_no_double_claim_with_20_claimers(db: AsyncSession) -> None:
    for i in range(60):
        await queue.enqueue(db, "noop", {"i": i}, commit=False)
    await db.commit()

    claimed: list[str] = []

    async def claimer(n: int) -> None:
        while True:
            async with get_sessionmaker()() as s:
                job = await queue.claim(s, f"w{n}")
            if job is None:
                return
            claimed.append(job.id)
            await asyncio.sleep(0)

    await asyncio.gather(*(claimer(n) for n in range(20)))
    assert len(claimed) == 60
    assert len(set(claimed)) == 60
    rows = (await db.execute(select(Job.status, Job.attempts))).all()
    assert all(r.status == "running" and r.attempts == 1 for r in rows)


async def test_idempotency_key_returns_same_job(db: AsyncSession) -> None:
    a = await queue.enqueue(db, "run_session_turn", {}, idempotency_key="msg-1")
    b = await queue.enqueue(db, "run_session_turn", {}, idempotency_key="msg-1")
    assert a == b
    assert len((await db.execute(select(Job))).scalars().all()) == 1


async def test_retry_then_fail(db: AsyncSession) -> None:
    await queue.enqueue(db, "import_project", {"x": 1}, max_attempts=2)
    job = await queue.claim(db, "w")
    assert job is not None
    assert await queue.fail(db, job, "boom") == "queued"
    # not claimable until run_after
    assert await queue.claim(db, "w") is None
    await db.execute(update(Job).values(run_after=datetime.now(UTC) - timedelta(seconds=1)))
    await db.commit()
    job2 = await queue.claim(db, "w")
    assert job2 is not None and job2.attempts == 2
    assert await queue.fail(db, job2, "boom again") == "failed"


async def test_janitor_marks_stale_jobs_and_sessions(db: AsyncSession) -> None:
    user = User(email="a@b.c", password_hash="x")
    db.add(user)
    await db.flush()
    project = Project(owner_id=user.id, name="p", source_type="empty", volume_name="v", status="ready")
    db.add(project)
    await db.flush()
    sess = Session(project_id=project.id, status="running")
    db.add(sess)
    await db.commit()

    await queue.enqueue(db, "run_session_turn", {}, session_id=sess.id)
    job = await queue.claim(db, "w")
    assert job is not None
    # fresh heartbeat: not stale
    assert await queue.janitor(db) == []
    await db.execute(update(Job).values(heartbeat_at=datetime.now(UTC) - timedelta(seconds=180)))
    await db.commit()
    assert await queue.janitor(db) == [job.id]
    await db.refresh(sess)
    assert sess.status == "interrupted"
    status = (await db.execute(select(Job.status))).scalar_one()
    assert status == "interrupted"


async def test_janitor_spares_kept_jobs_and_a_dropped_job_learns_it_from_its_heartbeat(
    db: AsyncSession,
) -> None:
    """ADR 0033: a worker's own live jobs are kept; the heartbeat of a job someone else ended returns False."""
    await queue.enqueue(db, "health_check", {})
    job = await queue.claim(db, "w")
    assert job is not None
    assert await queue.heartbeat(db, job.id) is True
    await db.execute(update(Job).values(heartbeat_at=datetime.now(UTC) - timedelta(seconds=3600)))
    await db.commit()
    assert await queue.interrupt_stale(db, keep={job.id}) == []  # its own worker is running it
    assert await queue.interrupt_stale(db) == [(job.id, None)]  # another worker's janitor
    assert await queue.heartbeat(db, job.id) is False
