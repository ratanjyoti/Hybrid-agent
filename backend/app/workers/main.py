"""Worker process: `python -m app.workers.main`.

Runs WORKER_CONCURRENCY main job slots and WORKER_SHORT_CONCURRENCY short-job slots as asyncio tasks. Each slot claims
a job (FOR UPDATE SKIP LOCKED), runs its handler with a heartbeat every 20 s, and records the outcome. Main slots take
any kind, short kinds first; short slots take only short kinds, so an import or a terminal command never waits behind
agent turns (ADR 0041). A janitor marks stale running jobs as interrupted (never one this process is running); a job
whose heartbeat finds it no longer running is dropped (ADR 0033).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
import time
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from app.core.logging import configure_logging, get_logger
from app.core.settings import get_settings
from app.db.session import get_sessionmaker
from app.jobs import queue
from app.jobs.queue import ClaimedJob
from app.workers.handlers import HANDLERS, JobCancelled

log = get_logger(__name__)

JANITOR_EVERY_S = 30.0

Handler = Callable[[ClaimedJob], Awaitable[None]]


# Jobs whose handler runs in this process now. The janitor never interrupts them: they are alive, even when the host
# slept and the wall clock jumped past the stale limit before their next beat (ADR 0033).
_LIVE_JOBS: set[str] = set()


async def _heartbeat_loop(job_id: str, stop: asyncio.Event, drop: Callable[[], object]) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=queue.HEARTBEAT_EVERY_S)
        except TimeoutError:
            # One failed beat (the database restarting) must not end the heartbeat: the next one may succeed, and
            # without beats the janitor marks a job that is still running as interrupted.
            try:
                async with get_sessionmaker()() as db:
                    running = await queue.heartbeat(db, job_id)
            except Exception as exc:
                log.warning("job.heartbeat_failed", error_type=type(exc).__name__)
                continue
            if not running:
                # Another worker's janitor ended the job. Its turn must stop here: a Resume starts a new one, and two
                # turns would work on one session at once (ADR 0033).
                log.warning("job.dropped", reason="no longer running")
                drop()
                return


async def run_job(job: ClaimedJob, handlers: dict[str, Handler] | None = None) -> str:
    """Run one claimed job with heartbeats. Returns the final status."""
    table = handlers if handlers is not None else HANDLERS
    structlog.contextvars.bind_contextvars(job_id=job.id, job_kind=job.kind, session_id=job.session_id)
    handler = table.get(job.kind)
    async with get_sessionmaker()() as db:
        if handler is None:
            await queue.set_status(db, job.id, "failed", f"unknown job kind {job.kind}")
            return "failed"
    stop = asyncio.Event()
    work: asyncio.Future[None] = asyncio.ensure_future(handler(job))
    dropped = False

    def drop() -> None:
        nonlocal dropped
        dropped = True
        work.cancel()  # as at a worker shutdown: the run stays open and Resume continues it

    hb = asyncio.create_task(_heartbeat_loop(job.id, stop, drop))
    _LIVE_JOBS.add(job.id)
    try:
        await work
    except asyncio.CancelledError:
        if not dropped:
            raise  # the worker is stopping
    except JobCancelled:
        if not dropped:
            async with get_sessionmaker()() as db:
                await queue.set_status(db, job.id, "cancelled")
            return "cancelled"
    except Exception as exc:
        log.exception("job.failed", error_type=type(exc).__name__)
        if not dropped:
            async with get_sessionmaker()() as db:
                return await queue.fail(db, job, f"{type(exc).__name__}: {exc}")
    finally:
        _LIVE_JOBS.discard(job.id)
        stop.set()
        hb.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):  # never replace the job's own result
            await hb
        structlog.contextvars.unbind_contextvars("job_id", "job_kind", "session_id")
    if dropped:
        return "interrupted"  # the janitor that ended the job already recorded it
    async with get_sessionmaker()() as db:
        await queue.complete(db, job.id)
    return "done"


async def _slot(worker_id: str, stop: asyncio.Event, *, short: bool = False) -> None:
    """One job slot. A short slot claims only queue.SHORT_KINDS (ADR 0041)."""
    lane = "short" if short else "main"
    while not stop.is_set():
        try:
            async with get_sessionmaker()() as db:
                job = await (queue.claim_short(db, worker_id) if short else queue.claim(db, worker_id))
        except Exception as exc:
            log.warning("worker.claim_error", lane=lane, error_type=type(exc).__name__)
            job = None
        if job is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=get_settings().WORKER_POLL_S)
            continue
        log.info("job.start", job_id=job.id, kind=job.kind, attempt=job.attempts, lane=lane)
        try:
            status = await run_job(job)
        except Exception as exc:
            # Recording the outcome failed (the database went away). The slot lives on: a dead slot claims nothing
            # again while the liveness check stays green. The janitor sees the job's missing heartbeat.
            log.exception("job.record_failed", job_id=job.id, error_type=type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=get_settings().WORKER_POLL_S)
            continue
        log.info("job.end", job_id=job.id, kind=job.kind, status=status, lane=lane)


def start_slots(worker_id: str, stop: asyncio.Event, main: int, short: int) -> list[asyncio.Task[None]]:
    """`main` slots for any job and `short` slots for short jobs only (ADR 0041)."""
    return [asyncio.create_task(_slot(worker_id, stop)) for _ in range(main)] + [
        asyncio.create_task(_slot(worker_id, stop, short=True)) for _ in range(short)
    ]


HEARTBEAT_FILE = "/tmp/ca-worker-alive"  # noqa: S108  (container-local liveness marker for the compose healthcheck)
LIVENESS_EVERY_S = 10.0


async def _liveness(stop: asyncio.Event) -> None:
    """Touch a file while the event loop is responsive; the compose healthcheck checks its age."""
    while not stop.is_set():
        with open(HEARTBEAT_FILE, "w") as fh:  # noqa: ASYNC230  (tiny local write)
            fh.write(str(time.time()))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=LIVENESS_EVERY_S)


async def announce_interrupted(rows: list[tuple[str, str | None]]) -> None:
    """Tell open browsers that these sessions were interrupted (the janitor already set their status)."""
    from app.events.writer import EventWriter

    for session_id in {sid for _, sid in rows if sid}:
        try:
            await EventWriter(session_id).emit(
                "session.status", {"status": "interrupted", "reason": queue.INTERRUPTED_REASON}
            )
        except Exception as exc:
            log.warning("worker.announce_failed", session_id=session_id, error_type=type(exc).__name__)


async def _janitor(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with get_sessionmaker()() as db:
                stale = await queue.interrupt_stale(db, keep=set(_LIVE_JOBS))
            if stale:
                log.warning("janitor.interrupted_jobs", job_ids=[j for j, _ in stale])
                await announce_interrupted(stale)
        except Exception as exc:
            log.warning("janitor.error", error_type=type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=JANITOR_EVERY_S)


async def _rpc(stop: asyncio.Event) -> None:
    """Serve the API's sandbox requests (file tree, files, changes, undo, merge; ADR 0005)."""
    from app import rpc
    from app.core.redis import get_redis
    from app.sandbox.session_ops import OPS

    await rpc.serve(get_redis(), OPS, stop)


IDLE_CHECK_EVERY_S = 60.0


async def _idle_sandboxes(stop: asyncio.Event) -> None:
    """Stop session sandboxes unused for SANDBOX_IDLE_MINUTES; they restart on the next command."""
    from app.sandbox.manager import get_manager

    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=IDLE_CHECK_EVERY_S)
        if stop.is_set():
            break
        try:
            stopped = await get_manager().stop_idle()
            if stopped:
                log.info("sandbox.idle_stopped", count=len(stopped))
        except Exception as exc:
            log.warning("sandbox.idle_stop_failed", error_type=type(exc).__name__)


async def _presence(stop: asyncio.Event) -> None:
    """Tell the API that a worker is running (ADR 0047)."""
    from app.core import presence
    from app.core.redis import get_redis

    while not stop.is_set():
        try:
            await presence.beat(get_redis())
        except Exception as exc:
            log.warning("worker.presence_failed", error_type=type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=presence.BEAT_EVERY_S)


GUARD_EVERY_S = 10.0


async def _disk_guard(stop: asyncio.Event) -> None:
    """Stop sandboxes that use too much disk (ADR 0047)."""
    from app.sandbox.manager import get_manager

    while not stop.is_set():
        try:
            stopped = await get_manager().enforce_disk()
            if stopped:
                log.warning("sandbox.disk_guard_stopped", containers=stopped)
        except Exception as exc:
            log.warning("sandbox.disk_guard_failed", error_type=type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=GUARD_EVERY_S)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    settings.validate_worker()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await run_worker(stop)


async def run_worker(stop: asyncio.Event) -> None:
    """The worker until `stop` is set: in a process of its own, or inside the API (WORKER_IN_API, ADR 0048)."""
    settings = get_settings()
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    from app.workers.startup import on_worker_start

    await on_worker_start()
    # Jobs this host was running before a restart or crash cannot still be running: interrupt them now instead of
    # waiting for the janitor (the container hostname survives `docker compose restart`).
    async with get_sessionmaker()() as db:
        leftover = await queue.interrupt_worker(db, f"{socket.gethostname()}:")
    if leftover:
        log.warning("worker.interrupted_leftover_jobs", job_ids=[j for j, _ in leftover])
        await announce_interrupted(leftover)
    log.info(
        "worker.start",
        worker_id=worker_id,
        concurrency=settings.WORKER_CONCURRENCY,
        short_concurrency=settings.WORKER_SHORT_CONCURRENCY,
    )
    tasks: list[asyncio.Task[Any]] = [
        *start_slots(worker_id, stop, settings.WORKER_CONCURRENCY, settings.WORKER_SHORT_CONCURRENCY)
    ]
    tasks.append(asyncio.create_task(_janitor(stop)))
    tasks.append(asyncio.create_task(_liveness(stop)))
    tasks.append(asyncio.create_task(_idle_sandboxes(stop)))
    tasks.append(asyncio.create_task(_rpc(stop)))
    tasks.append(asyncio.create_task(_presence(stop)))
    if settings.HOST_MIN_FREE_GB or settings.SANDBOX_MAX_PROJECT_MB:
        tasks.append(asyncio.create_task(_disk_guard(stop)))
    await stop.wait()
    log.info("worker.stopping")
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    try:
        async with get_sessionmaker()() as db:
            stopped = await queue.interrupt_worker(db, worker_id)
        if stopped:
            log.warning("worker.interrupted_jobs", job_ids=[j for j, _ in stopped])
            await announce_interrupted(stopped)
    except Exception as exc:
        log.warning("worker.interrupt_failed", error_type=type(exc).__name__)
    log.info("worker.stop")


if __name__ == "__main__":
    asyncio.run(main())
