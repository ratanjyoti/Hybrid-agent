"""Short jobs get their own worker lane (ADR 0041). QA 2026-12-14: with both slots running agent turns, a 1 s import
waited up to 620 s and a terminal command 367 s in the single FIFO queue."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.core.settings import Settings, get_settings
from app.jobs import queue
from app.jobs.queue import ClaimedJob
from app.workers import main as worker
from app.workers.handlers import HANDLERS


class _Db:
    async def __aenter__(self) -> _Db:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def _job(job_id: str, kind: str) -> ClaimedJob:
    return ClaimedJob(id=job_id, kind=kind, payload={}, attempts=1, max_attempts=1, session_id=None)


def test_every_job_kind_has_a_lane() -> None:
    """A new handler must be placed on purpose: only turns and evaluations may hold a main slot for minutes."""
    assert {
        "import_project",
        "delete_project_volume",
        "cleanup_session",
        "terminal_command",
    } <= queue.SHORT_KINDS
    assert set(HANDLERS) - queue.SHORT_KINDS == {"run_session_turn", "run_eval"}


def test_the_short_lane_is_on_by_default_and_can_be_turned_off() -> None:
    field = Settings.model_fields["WORKER_SHORT_CONCURRENCY"]
    assert field.default == 1
    assert any(getattr(m, "ge", None) == 0 for m in field.metadata)


async def test_an_import_runs_while_every_main_slot_runs_a_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    pending = [_job("turn1", "run_session_turn"), _job("turn2", "run_session_turn")]
    claimed_by: dict[str, str] = {}

    async def claim(db: Any, worker_id: str) -> ClaimedJob | None:
        pending.sort(key=lambda j: j.kind not in queue.SHORT_KINDS)  # short kinds first, as the SQL does
        if not pending:
            return None
        job = pending.pop(0)
        claimed_by[job.id] = "main"
        return job

    async def claim_short(db: Any, worker_id: str) -> ClaimedJob | None:
        for job in pending:
            if job.kind in queue.SHORT_KINDS:
                pending.remove(job)
                claimed_by[job.id] = "short"
                return job
        return None

    turns_started: list[str] = []
    both_turns_running, release_turns, imported = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def run_job(job: ClaimedJob) -> str:
        if job.kind == "run_session_turn":
            turns_started.append(job.id)
            if len(turns_started) == 2:
                both_turns_running.set()
            await release_turns.wait()  # a turn runs for minutes
        else:
            imported.set()
        return "done"

    monkeypatch.setattr(worker, "get_sessionmaker", lambda: _Db)
    monkeypatch.setattr(get_settings(), "WORKER_POLL_S", 0.01)
    monkeypatch.setattr(queue, "claim", claim)
    monkeypatch.setattr(queue, "claim_short", claim_short)
    monkeypatch.setattr(worker, "run_job", run_job)

    stop = asyncio.Event()
    tasks = worker.start_slots("w1", stop, main=2, short=1)
    try:
        await asyncio.wait_for(both_turns_running.wait(), timeout=5)
        assert claimed_by == {"turn1": "main", "turn2": "main"}  # the short lane never takes a turn
        pending.append(_job("imp", "import_project"))
        await asyncio.wait_for(imported.wait(), timeout=5)
        assert claimed_by["imp"] == "short"
        assert not release_turns.is_set()  # both turns were still running
    finally:
        release_turns.set()
        stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)


async def test_the_worker_starts_main_and_short_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    lanes: list[bool] = []

    async def slot(worker_id: str, stop: asyncio.Event, *, short: bool = False) -> None:
        lanes.append(short)

    monkeypatch.setattr(worker, "_slot", slot)
    await asyncio.gather(*worker.start_slots("w1", asyncio.Event(), main=2, short=1))
    assert sorted(lanes) == [False, False, True]
    lanes.clear()
    await asyncio.gather(*worker.start_slots("w1", asyncio.Event(), main=2, short=0))  # lane turned off
    assert lanes == [False, False]
