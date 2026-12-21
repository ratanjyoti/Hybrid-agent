"""Short jobs never wait behind agent turns (ADR 0041): the short lane's claim and the main slots' short-first order,
against the real claim SQL. Database only: no sandbox, no Redis."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job
from app.db.session import get_sessionmaker
from app.jobs import queue

pytestmark = pytest.mark.integration


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    """Only the jobs table is emptied: these tests need no other rows and leave Redis alone."""
    async with get_sessionmaker()() as session:
        await session.execute(text("TRUNCATE jobs"))
        await session.commit()
        yield session


async def _status(db: AsyncSession, job_id: str) -> str:
    return str((await db.execute(select(Job.status).where(Job.id == job_id))).scalar_one())


async def test_an_import_starts_while_both_main_slots_run_turns(db: AsyncSession) -> None:
    """The QA case: two turns hold both main slots, then a project import is queued."""
    turn1 = await queue.enqueue(db, "run_session_turn", {"n": 1})
    turn2 = await queue.enqueue(db, "run_session_turn", {"n": 2})
    assert await queue.claim_short(db, "w:short") is None  # the short lane never takes a turn
    main1 = await queue.claim(db, "w:main1")
    main2 = await queue.claim(db, "w:main2")
    assert main1 is not None and main2 is not None and {main1.id, main2.id} == {turn1, turn2}

    imp = await queue.enqueue(db, "import_project", {"project_id": "P1"})
    job = await queue.claim_short(db, "w:short")
    assert job is not None and job.id == imp and job.kind == "import_project" and job.attempts == 1
    assert await _status(db, imp) == "running"
    assert await _status(db, turn1) == "running" and await _status(db, turn2) == "running"


async def test_main_slots_take_short_jobs_before_older_turns(db: AsyncSession) -> None:
    turn1 = await queue.enqueue(db, "run_session_turn", {"n": 1})
    turn2 = await queue.enqueue(db, "run_session_turn", {"n": 2})
    imp = await queue.enqueue(db, "import_project", {"project_id": "P1"})
    order = []
    while (job := await queue.claim(db, "w:main")) is not None:
        order.append(job.id)
    assert order == [imp, turn1, turn2]  # short first, then the turns oldest first


async def test_jobs_queued_in_one_transaction_keep_their_order(db: AsyncSession) -> None:
    """created_at is the transaction's start time, so equal times are ordered by id: the same order every time."""
    ids = [await queue.enqueue(db, "terminal_command", {"n": i}, commit=False) for i in range(3)]
    await db.commit()
    got = []
    while (job := await queue.claim_short(db, "w:short")) is not None:
        got.append(job.id)
    assert got == sorted(ids)


async def test_the_short_lane_keeps_retry_backoff_and_skips_finished_jobs(db: AsyncSession) -> None:
    imp = await queue.enqueue(db, "import_project", {"project_id": "P1"}, max_attempts=2)
    done = await queue.enqueue(db, "delete_project_volume", {"volume": "ca_ws_x"})
    await db.execute(update(Job).where(Job.id == done).values(status="done"))
    await db.commit()
    job = await queue.claim_short(db, "w:short")
    assert job is not None and job.id == imp
    assert await queue.fail(db, job, "network down") == "queued"
    assert await queue.claim_short(db, "w:short") is None  # waits for run_after
    await db.execute(update(Job).values(run_after=datetime.now(UTC) - timedelta(seconds=1)))
    await db.commit()
    again = await queue.claim_short(db, "w:short")
    assert again is not None and again.id == imp and again.attempts == 2


async def test_no_double_claim_between_the_lanes(db: AsyncSession) -> None:
    kinds = ["import_project", "terminal_command", "run_session_turn", "run_eval"]
    for i in range(40):
        await queue.enqueue(db, kinds[i % 4], {"i": i}, commit=False)
    await db.commit()
    claimed: list[tuple[str, str, str]] = []

    async def claimer(n: int, short: bool) -> None:
        while True:
            async with get_sessionmaker()() as s:
                job = await (queue.claim_short(s, f"s{n}") if short else queue.claim(s, f"m{n}"))
            if job is None:
                return
            claimed.append(("short" if short else "main", job.id, job.kind))
            await asyncio.sleep(0)

    await asyncio.gather(*(claimer(n, short=n % 2 == 0) for n in range(12)))
    assert len(claimed) == 40 and len({job_id for _, job_id, _ in claimed}) == 40
    assert all(kind in queue.SHORT_KINDS for lane, _, kind in claimed if lane == "short")
