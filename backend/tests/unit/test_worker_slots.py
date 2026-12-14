"""Worker slots survive database errors (QA 2026-12-13). One failed heartbeat used to end the heartbeat task, its error
then replaced the job's result, and the slot task died: after WORKER_CONCURRENCY such errors the worker claimed nothing
while its liveness check stayed green. Plus: a retried private import keeps its token."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest

from app.jobs import queue
from app.jobs.queue import ClaimedJob
from app.workers import main as worker


class _Db:
    async def __aenter__(self) -> _Db:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def _job(kind: str = "demo") -> ClaimedJob:
    return ClaimedJob(id="j1", kind=kind, payload={}, attempts=1, max_attempts=1, session_id=None)


@pytest.fixture
def fake_db(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    done: list[str] = []
    monkeypatch.setattr(worker, "get_sessionmaker", lambda: _Db)
    monkeypatch.setattr(queue, "HEARTBEAT_EVERY_S", 0.01)

    async def complete(db: Any, job_id: str) -> None:
        done.append(job_id)

    monkeypatch.setattr(queue, "complete", complete)
    return done


async def test_a_failed_heartbeat_does_not_replace_the_job_result(
    fake_db: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    beats = 0

    async def heartbeat(db: Any, job_id: str) -> None:
        nonlocal beats
        beats += 1
        raise ConnectionError("database restarting")

    monkeypatch.setattr(queue, "heartbeat", heartbeat)

    async def handler(job: ClaimedJob) -> None:
        await asyncio.sleep(0.08)  # several heartbeats fail while the job runs

    assert await worker.run_job(_job(), {"demo": handler}) == "done"
    assert fake_db == ["j1"] and beats >= 2  # it kept beating after the first failure


async def test_a_job_another_janitor_ended_is_dropped_not_run_on(
    fake_db: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live 2026-12-14: after the PC slept, a janitor marked a still-running turn interrupted; nothing stopped it,
    and the Resume's new turn worked on the same session beside it (ADR 0033)."""
    recorded: list[str] = []

    async def heartbeat(db: Any, job_id: str) -> bool:
        return False  # the row is no longer running

    async def set_status(db: Any, job_id: str, status: str, error: str | None = None) -> None:
        recorded.append(status)

    monkeypatch.setattr(queue, "heartbeat", heartbeat)
    monkeypatch.setattr(queue, "set_status", set_status)
    cancelled = asyncio.Event()

    async def handler(job: ClaimedJob) -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    status = await asyncio.wait_for(worker.run_job(_job(), {"demo": handler}), timeout=5)
    assert status == "interrupted" and cancelled.is_set()
    assert fake_db == [] and recorded == []  # the janitor's record stands
    assert not worker._LIVE_JOBS


async def test_a_worker_shutdown_still_cancels_the_job(
    fake_db: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def heartbeat(db: Any, job_id: str) -> bool:
        return True

    monkeypatch.setattr(queue, "heartbeat", heartbeat)
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(job: ClaimedJob) -> None:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    slot = asyncio.create_task(worker.run_job(_job(), {"demo": handler}))
    await asyncio.wait_for(started.wait(), timeout=5)
    assert "j1" in worker._LIVE_JOBS
    slot.cancel()
    with pytest.raises(asyncio.CancelledError):
        await slot
    assert cancelled.is_set() and fake_db == [] and not worker._LIVE_JOBS


async def test_the_janitor_spares_the_jobs_this_process_runs(
    fake_db: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a sleep the wall clock jumps an hour: the janitor (30 s timer) used to run before the job's own beat
    and interrupt the job its own process was running."""

    async def heartbeat(db: Any, job_id: str) -> bool:
        return True

    kept: list[set[str]] = []
    stop = asyncio.Event()

    async def interrupt_stale(db: Any, now: Any = None, keep: Any = ()) -> list[tuple[str, str | None]]:
        kept.append(set(keep))
        stop.set()
        return []

    monkeypatch.setattr(queue, "heartbeat", heartbeat)
    monkeypatch.setattr(queue, "interrupt_stale", interrupt_stale)
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(job: ClaimedJob) -> None:
        started.set()
        await release.wait()

    slot = asyncio.create_task(worker.run_job(_job(), {"demo": handler}))
    await asyncio.wait_for(started.wait(), timeout=5)
    await asyncio.wait_for(worker._janitor(stop), timeout=5)
    release.set()
    assert await slot == "done"
    assert kept == [{"j1"}]


async def test_a_slot_lives_on_when_recording_a_result_fails(
    fake_db: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = [_job(), _job()]
    ran: list[str] = []
    stop = asyncio.Event()

    async def claim(db: Any, worker_id: str) -> ClaimedJob | None:
        return jobs.pop(0) if jobs else None

    async def run_job(job: ClaimedJob) -> str:
        ran.append(job.id)
        if len(ran) == 1:
            raise ConnectionError("database went away while saving the result")
        stop.set()
        return "done"

    monkeypatch.setattr(queue, "claim", claim)
    monkeypatch.setattr(worker, "run_job", run_job)
    await asyncio.wait_for(worker._slot("w1", stop), timeout=5)
    assert ran == ["j1", "j1"]  # the second job was claimed after the first one's error


async def test_a_private_import_retried_after_a_network_error_still_has_its_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The queue retries a transient import failure; the token used to be taken (GETDEL) by the first attempt, so
    the retry cloned a private repository without it."""
    from app.core.redis import import_token_key
    from app.db.models import Project
    from app.sandbox.detect import VerifyConfig
    from app.sandbox.workspace import ImportResult, Workspace
    from app.workers import handlers

    project = Project(id="P1", source_type="git", repo_url="https://example.com/r.git", settings={})
    store: dict[str, str] = {import_token_key("P1"): "ghp_SECRET"}

    class _Redis:
        async def get(self, key: str) -> str | None:
            return store.get(key)

        async def delete(self, key: str) -> None:
            store.pop(key, None)

    class _ProjectDb(_Db):
        async def get(self, model: Any, pid: str) -> Project:
            return project

        async def commit(self) -> None:
            return None

    tokens: list[str | None] = []

    async def import_git(
        self: Workspace, url: str, token: str | None = None, branch: str | None = None
    ) -> Any:
        tokens.append(token)
        if len(tokens) == 1:
            raise ConnectionError("network down")
        return ImportResult(head="abc", default_branch="main", file_count=1, verify=VerifyConfig())

    monkeypatch.setattr(handlers, "get_redis", _Redis)
    monkeypatch.setattr(handlers, "get_sessionmaker", lambda: _ProjectDb)
    monkeypatch.setattr(handlers, "get_manager", lambda: None)
    monkeypatch.setattr(Workspace, "import_git", import_git)
    payload = {"project_id": "P1", "has_token": True}
    job = ClaimedJob(
        id="j1", kind="import_project", payload=payload, attempts=1, max_attempts=3, session_id=None
    )
    with pytest.raises(ConnectionError):
        await handlers.import_project(job)
    assert store  # kept for the retry
    await handlers.import_project(dataclasses.replace(job, attempts=2))
    assert tokens == ["ghp_SECRET", "ghp_SECRET"] and not store  # used again, then deleted
    assert project.status == "ready"
