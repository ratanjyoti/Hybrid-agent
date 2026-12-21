"""M5 acceptance: session turns through the API, the job queue, the worker handler and the SSE stream.

- post a message; the SSE stream delivers the ordered events; a reconnect with Last-Event-ID loses none
- stop works within 2 s
- a worker that dies mid-run leaves an `interrupted` session, and resume completes the run
Plus ask mode, approvals for policy "ask" commands, invalid intake output, and the session endpoints.

The API runs in a real uvicorn server (SSE needs real streaming); jobs run in an in-process worker loop with the real
`run_job` and handlers; the FakeModel answers (LLM_MODE=fake).
Run in the worker service: `docker compose run --rm worker pytest tests/integration/test_session_flow.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import socket
import time
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from sqlalchemy import select

from app import rpc
from app.agent import session_turn
from app.agent.context import ProjectContextCache
from app.agent.session_turn import TurnDeps
from app.agent.store import DbRunStore
from app.core.redis import get_redis
from app.core.settings import Settings
from app.db.models import Approval, Event, Job, Project, Run, Task, User
from app.db.models import Session as SessionRow
from app.db.session import get_sessionmaker
from app.jobs import queue
from app.llm.client import ModelClient
from app.llm.fake import FakeModel
from app.registry.registry import Registry
from app.registry.schema import load_registry_file
from app.router.engine import Router, get_router
from app.sandbox.manager import SandboxManager, session_container_name
from app.sandbox.session_ops import OPS
from app.sandbox.workspace import Workspace
from app.workers.main import announce_interrupted, run_job
from tests.support.docker_vercel import make_manager, session_volumes

pytestmark = [pytest.mark.integration, pytest.mark.docker]

BACKEND = Path(__file__).resolve().parents[2]
SCRIPTS = [BACKEND / "app" / "llm" / "fake_scripts", BACKEND / "tests" / "fixtures" / "fake_scripts"]
ORIGIN = "http://localhost:3400"
LOGIN = {"email": "admin@example.com", "password": "correct horse battery staple"}

FILES = {
    "README.md": "# Calc\n",
    "calc.py": "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n",
    "tests/__init__.py": "",
    "tests/test_calc.py": (
        "import unittest\n\nfrom calc import add, mul\n\n\nclass CalcTest(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
        "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
    ),
    ".agent/agent.yaml": 'test: ["python -m unittest discover -s tests -t . -v"]\n',
}


# ---------------------------------------------------------------------- fixtures
def quiet_router(**defaults: object) -> Router:
    """The project's routing.yaml without review sampling (so a run reviews only when a rule or tag says so)."""
    base = get_router()
    update = {"review_sample_rate": 0.0, **defaults}
    return Router(base.routing.model_copy(update={"defaults": base.defaults.model_copy(update=update)}))


def fake_deps() -> TurnDeps:
    registry = Registry(
        file=load_registry_file(BACKEND / "config" / "models.yaml"),
        settings=Settings(LLM_MODE="fake"),
        env={},
    )
    return TurnDeps(
        client=ModelClient(registry, fake=FakeModel(SCRIPTS)),
        router=quiet_router(),
        manager=make_manager(),
        sessionmaker=get_sessionmaker(),
        redis=get_redis(),
        store=DbRunStore(),
        context_cache=ProjectContextCache(),
        approval_poll_s=0.1,
    )


@dataclass
class Stack:
    http: httpx.AsyncClient  # logged in, against the real server
    base: str
    project_id: str
    manager: SandboxManager


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _worker_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        async with get_sessionmaker()() as db:
            job = await queue.claim(db, "test-host:1")
        if job is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 0.05)
            continue
        await run_job(job)


@pytest.fixture
async def stack(admin: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Stack]:
    monkeypatch.setattr(session_turn, "default_deps", fake_deps)
    from app.main import create_app

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=port, lifespan="off", log_level="warning")
    )
    serve = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)

    manager = make_manager()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in FILES.items():
            zf.writestr(name, text)
    zip_path = tmp_path / "calc.zip"
    zip_path.write_bytes(buf.getvalue())
    # Its own workspace volume per run, so parts of the suite can run side by side (with their own SANDBOX_PREFIX).
    project_id = os.environ.get("TEST_STACK_PROJECT", "01PROJECTSESSIONFLOW000001")
    ws = Workspace(manager, project_id)
    result = await ws.import_zip(str(zip_path))
    await ws.close_import_container()
    async with get_sessionmaker()() as db:
        db.add(
            Project(
                id=project_id,
                owner_id=admin.id,
                name="calc",
                source_type="zip",
                volume_name=ws.volume,
                status="ready",
                settings={"verify_detected": result.verify.to_dict(), "languages": result.verify.languages},
            )
        )
        await db.commit()

    stop = asyncio.Event()
    worker = asyncio.create_task(_worker_loop(stop))
    rpc_server = asyncio.create_task(rpc.serve(get_redis(), OPS, stop))
    base = f"http://127.0.0.1:{port}"
    async with httpx.AsyncClient(base_url=base, headers={"Origin": ORIGIN}, timeout=30) as http:
        r = await http.post("/api/v1/auth/login", json=LOGIN)
        assert r.status_code == 200, r.text
        try:
            yield Stack(http, base, project_id, manager)
        finally:
            stop.set()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(worker, 10)
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(rpc_server, 10)
            server.should_exit = True
            await asyncio.wait_for(serve, 10)
            async with get_sessionmaker()() as db:
                sids = list((await db.execute(select(SessionRow.id))).scalars())
            for sid in sids:
                await manager.remove_container(session_container_name(sid))
            await manager.remove_volume(ws.volume)


# ---------------------------------------------------------------------- helpers
@dataclass
class Sse:
    id: int
    event: str
    data: dict[str, Any]


async def read_sse(
    http: httpx.AsyncClient,
    session_id: str,
    until: Callable[[Sse], bool],
    *,
    last_event_id: int | None = None,
    timeout: float = 60,
    pings: list[str] | None = None,
) -> list[Sse]:
    """Read the stream until `until(event)` is true; returns the events read (comments go to `pings`)."""
    headers = {"Last-Event-ID": str(last_event_id)} if last_event_id is not None else {}
    out: list[Sse] = []

    async def _read() -> None:
        async with http.stream("GET", f"/api/v1/sessions/{session_id}/events", headers=headers) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            fields: dict[str, str] = {}
            async for line in r.aiter_lines():
                if line.startswith(":"):
                    if pings is not None:
                        pings.append(line)
                    continue
                if line == "":
                    if "id" in fields:
                        ev = Sse(int(fields["id"]), fields["event"], json.loads(fields["data"]))
                        out.append(ev)
                        if until(ev):
                            return
                    fields = {}
                    continue
                key, _, value = line.partition(": ")
                fields[key] = value

    await asyncio.wait_for(_read(), timeout)
    return out


async def create_session(stack: Stack, text: str, **extra: Any) -> str:
    r = await stack.http.post(f"/api/v1/projects/{stack.project_id}/sessions", json={"text": text, **extra})
    assert r.status_code == 201, r.text
    return str(r.json()["session"]["id"])


async def wait_db(check: Callable[[], Awaitable[bool]], timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while not await check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


async def events_of(session_id: str) -> list[Event]:
    async with get_sessionmaker()() as db:
        return list(
            (
                await db.execute(select(Event).where(Event.session_id == session_id).order_by(Event.seq))
            ).scalars()
        )


async def has_event(
    session_id: str, type_: str, pred: Callable[[dict[str, Any]], bool] | None = None
) -> bool:
    return any(e.type == type_ and (pred is None or pred(e.payload)) for e in await events_of(session_id))


def is_status(status: str) -> Callable[[Sse], bool]:
    return lambda e: e.event == "session.status" and e.data["status"] == status


# ---------------------------------------------------------------------- acceptance
async def test_build_turn_streams_ordered_events_and_reconnect_loses_none(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import sessions as sessions_api

    monkeypatch.setattr(sessions_api, "SSE_HEARTBEAT_S", 0.3)
    sid = await create_session(stack, "[fake:turn_build] add(2, 3) returns -1, fix it")

    first = await read_sse(stack.http, sid, lambda e: e.event == "tool.started")
    assert first[0].event == "message.created" and first[0].data["role"] == "user"
    # Disconnected; the run goes on. Reconnect from the last ID we saw.
    pings: list[str] = []
    rest = await read_sse(stack.http, sid, is_status("idle"), last_event_id=first[-1].id, pings=pings)
    got = first + rest
    assert [e.id for e in got] == list(range(1, len(got) + 1)), "ordered and gap-free across the reconnect"

    stored = await events_of(sid)
    assert [(e.seq, e.type) for e in stored] == [(e.id, e.event) for e in got]
    types = [e.event for e in got]
    for expected in (
        "message.created",
        "session.status",
        "routing.decision",
        "task.status",
        "run.started",
        "message.delta",
        "tool.started",
        "tool.output",
        "file.changed",
        "tool.completed",
        "run.completed",
        "session.summary",
    ):
        assert expected in types, expected
    summary = next(e for e in got if e.event == "session.summary").data
    assert [f["path"] for f in summary["changed_files"]] == ["calc.py"]
    assert summary["model_mix"] and summary["outcome"] == "finished"

    # The stream stays open while idle and sends heartbeats.
    with contextlib.suppress(TimeoutError):
        await read_sse(stack.http, sid, lambda e: True, last_event_id=got[-1].id, pings=pings, timeout=1.0)
    assert ": ping" in pings

    async with get_sessionmaker()() as db:
        session = await db.get(SessionRow, sid)
        assert session is not None and session.status == "idle"
        assert session.title == "Fix add() in calc.py"  # intake's summary (ADR 0013): no title model call
        assert session.branch and session.base_commit and session.cost_usd > 0
        task = (await db.execute(select(Task).where(Task.session_id == sid))).scalar_one()
        assert task.status == "passed" and task.model_id == "fake-open"
        kinds = sorted((await db.execute(select(Run.kind).where(Run.session_id == sid))).scalars())
        # ADR 0013: build turns take the title from intake. ADR 0016: a bugfix gets the logic check's contract call.
        assert kinds == ["executor", "intake", "logic_contract"]
        job = (await db.execute(select(Job).where(Job.session_id == sid))).scalar_one()
        assert job.status == "done"

    # Follow-up message: the agent continues in the same worktree, with the session history in the task message.
    r = await stack.http.post(
        f"/api/v1/sessions/{sid}/messages", json={"text": "[fake:turn_ask] what changed?", "mode": "ask"}
    )
    assert r.status_code == 202
    more = await read_sse(stack.http, sid, is_status("idle"), last_event_id=got[-1].id)
    assert more[0].event == "message.created"
    assert any(e.event == "message.completed" and "calc.py" in e.data["text"] for e in more)

    transcript = (await stack.http.get(f"/api/v1/sessions/{sid}/transcript")).json()
    kinds = [i["kind"] for i in transcript["items"]]
    assert kinds[0] == "message" and "tool" in kinds and "summary" in kinds
    messages = [i for i in transcript["items"] if i["kind"] == "message"]
    assert [m["role"] for m in messages][:1] == ["user"] and messages[-1]["role"] == "assistant"
    assert transcript["last_seq"] == more[-1].id and transcript["status"] == "idle"


async def test_stop_within_two_seconds(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:turn_slow] do the slow thing")
    await read_sse(stack.http, sid, lambda e: e.event == "tool.started" and e.data["tool"] == "bash")
    await asyncio.sleep(0.3)  # the command is running
    t0 = time.monotonic()
    r = await stack.http.post(f"/api/v1/sessions/{sid}/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopping"
    await wait_db(lambda: has_event(sid, "session.status", lambda p: p["status"] == "stopped"), timeout=10)
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0, f"stop took {elapsed:.2f} s"

    async with get_sessionmaker()() as db:
        session = await db.get(SessionRow, sid)
        assert session is not None and session.status == "stopped"
        task = (await db.execute(select(Task).where(Task.session_id == sid))).scalar_one()
        assert task.status == "cancelled"
    await wait_db(lambda: _job_status(sid, "cancelled"), timeout=10)
    events = await events_of(sid)
    bash_done = next(e for e in events if e.type == "tool.completed")
    assert bash_done.payload["status"] == "cancelled"

    # A new message after a stop runs normally (the stop flag is cleared).
    r = await stack.http.post(
        f"/api/v1/sessions/{sid}/messages", json={"text": "[fake:turn_ask] hello", "mode": "ask"}
    )
    assert r.status_code == 202
    await wait_db(lambda: _session_status(sid, "idle"), timeout=30)


async def test_resume_after_stop_continues_the_stopped_task(stack: Stack) -> None:
    """Resume after a Stop goes on with the same task: no second intake, no second task."""
    sid = await create_session(stack, "[fake:turn_resume] fix add()")
    await read_sse(stack.http, sid, lambda e: e.event == "tool.started" and e.data["tool"] == "bash")
    r = await stack.http.post(f"/api/v1/sessions/{sid}/stop")
    assert r.json()["status"] == "stopping"
    await wait_db(lambda: _session_status(sid, "stopped"), timeout=10)

    r = await stack.http.post(f"/api/v1/sessions/{sid}/resume")
    assert r.status_code == 202, r.text
    await wait_db(lambda: _session_status(sid, "idle"), timeout=60)
    async with get_sessionmaker()() as db:
        tasks = list((await db.execute(select(Task).where(Task.session_id == sid))).scalars())
        assert len(tasks) == 1 and tasks[0].status == "passed" and tasks[0].attempts == 2
        runs = list((await db.execute(select(Run).where(Run.session_id == sid))).scalars())
        kinds = sorted(r.kind for r in runs if r.kind in {"intake", "planner", "executor"})
        assert kinds == ["executor", "executor", "intake"]  # one intake: the resume did not start over
        assert sorted(r.outcome or "" for r in runs if r.kind == "executor") == ["cancelled", "finished"]


async def _job_status(sid: str, status: str) -> bool:
    async with get_sessionmaker()() as db:
        return status in set((await db.execute(select(Job.status).where(Job.session_id == sid))).scalars())


async def _session_status(sid: str, status: str) -> bool:
    async with get_sessionmaker()() as db:
        s = await db.get(SessionRow, sid)
        return s is not None and s.status == status


async def test_worker_dies_mid_run_then_resume_completes(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No background worker for the first part: we run the job by hand and "kill" it.
    r = await stack.http.post(
        f"/api/v1/projects/{stack.project_id}/sessions", json={"text": "[fake:turn_resume] fix add()"}
    )
    sid = r.json()["session"]["id"]
    await wait_db(lambda: has_event(sid, "tool.started", lambda p: p["tool"] == "bash"), timeout=60)
    async with get_sessionmaker()() as db:
        job = (await db.execute(select(Job).where(Job.session_id == sid))).scalar_one()
        assert job.status == "running"
        crashed_job, locked_by = job.id, job.locked_by
    # Simulate the crash: the worker process is gone (stop the in-process loop's current job abruptly).
    for task in asyncio.all_tasks():
        coro = task.get_coro()
        if coro is not None and getattr(coro, "__qualname__", "") == "_worker_loop":
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    async with get_sessionmaker()() as db:
        assert (await db.get(Job, crashed_job)).status == "running"  # type: ignore[union-attr]
        # The janitor finds the job without a heartbeat (as 2 minutes later) ...
        rows = await queue.interrupt_stale(db, now=datetime.now(UTC) + timedelta(seconds=200))
    assert rows == [(crashed_job, sid)] and locked_by == "test-host:1"
    await announce_interrupted(rows)
    async with get_sessionmaker()() as db:
        session = await db.get(SessionRow, sid)
        assert session is not None and session.status == "interrupted"
    assert await has_event(sid, "session.status", lambda p: p["status"] == "interrupted")

    # Resume: a new job runs the turn again; the interrupted task is reused and finishes. Two Resume clicks at once
    # (a double click, two tabs) start one turn: the other gets 409.
    stop = asyncio.Event()
    worker = asyncio.create_task(_worker_loop(stop))
    try:
        replies = await asyncio.gather(*(stack.http.post(f"/api/v1/sessions/{sid}/resume") for _ in range(2)))
        assert sorted(r.status_code for r in replies) == [202, 409], [r.text for r in replies]
        await wait_db(lambda: _session_status(sid, "idle"), timeout=60)
    finally:
        stop.set()
        await asyncio.wait_for(worker, 10)
    async with get_sessionmaker()() as db:
        jobs = list((await db.execute(select(Job).where(Job.session_id == sid))).scalars())
        assert len(jobs) == 2  # the crashed one and one resume
        tasks = list((await db.execute(select(Task).where(Task.session_id == sid))).scalars())
        assert len(tasks) == 1 and tasks[0].status == "passed" and tasks[0].attempts == 2
        outcomes = sorted(
            (r.kind, r.outcome or "")
            for r in (await db.execute(select(Run).where(Run.session_id == sid))).scalars()
        )
        assert ("executor", "interrupted") in outcomes and ("executor", "finished") in outcomes
    transcript = (await stack.http.get(f"/api/v1/sessions/{sid}/transcript")).json()
    runs = [i for i in transcript["items"] if i["kind"] == "run"]
    assert [r["outcome"] for r in runs] == ["interrupted", "finished"]
    assert all(i["status"] != "running" for i in transcript["items"] if i["kind"] == "tool")
    cat = await stack.manager.exec(
        await stack.manager.ensure_session_container(stack.project_id, sid),
        ["cat", "calc.py"],
        workdir=f"/workspace/.worktrees/{sid}",
    )
    assert "return a + b" in cat.stdout
    r = await stack.http.post(f"/api/v1/sessions/{sid}/resume")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_resumable"


async def test_worker_restart_interrupts_its_jobs_at_once(admin: User) -> None:
    async with get_sessionmaker()() as db:
        db.add(
            Project(
                id="01PROJECTRESTART0000000001",
                owner_id=admin.id,
                name="p",
                source_type="empty",
                volume_name="ca_ws_r",
            )
        )
        s = SessionRow(project_id="01PROJECTRESTART0000000001", status="running")
        db.add(s)
        await db.flush()
        await queue.enqueue(db, "noop_test", {}, session_id=s.id)
        claimed = await queue.claim(db, "other-host:7")
        assert claimed is not None
        assert await queue.interrupt_worker(db, "some-host:") == []
        rows = await queue.interrupt_worker(db, "other-host:")
        assert rows == [(claimed.id, s.id)]
        await db.refresh(s)
        assert s.status == "interrupted"


async def test_approval_for_ask_command(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:turn_approval] push it")
    evs = await read_sse(stack.http, sid, lambda e: e.event == "approval.requested")
    req = evs[-1].data
    assert req["kind"] == "command" and req["payload"]["command"] == "git push origin HEAD"
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=10)
    detail = (await stack.http.get(f"/api/v1/sessions/{sid}")).json()
    assert [a["id"] for a in detail["pending_approvals"]] == [req["approval_id"]]

    r = await stack.http.post(
        f"/api/v1/approvals/{req['approval_id']}", json={"decision": "allow", "scope": "session"}
    )
    assert r.status_code == 200 and r.json()["status"] == "allowed"
    r = await stack.http.post(f"/api/v1/approvals/{req['approval_id']}", json={"decision": "deny"})
    assert r.status_code == 409
    await wait_db(lambda: _session_status(sid, "idle"), timeout=30)
    events = await events_of(sid)
    bash = next(e for e in events if e.type == "tool.completed")
    assert bash.payload["status"] != "denied"  # it ran (and failed: there is no remote)
    statuses = [e.payload["status"] for e in events if e.type == "session.status"]
    assert statuses == ["running", "waiting_approval", "running", "idle"]

    # "Allow for this session": the same command runs without asking again.
    r = await stack.http.post(f"/api/v1/sessions/{sid}/messages", json={"text": "[fake:turn_approval] again"})
    assert r.status_code == 202
    await wait_db(lambda: _session_status(sid, "idle"), timeout=30)
    async with get_sessionmaker()() as db:
        assert (
            len(list((await db.execute(select(Approval).where(Approval.session_id == sid))).scalars())) == 1
        )


async def test_stop_while_waiting_for_approval(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:turn_approval] push it")
    await read_sse(stack.http, sid, lambda e: e.event == "approval.requested")
    r = await stack.http.post(f"/api/v1/sessions/{sid}/stop")
    assert r.json()["status"] == "stopping"
    await wait_db(lambda: _session_status(sid, "stopped"), timeout=10)
    async with get_sessionmaker()() as db:
        approval = (await db.execute(select(Approval).where(Approval.session_id == sid))).scalar_one()
        assert approval.status == "expired"


async def test_invalid_intake_output_falls_back_to_a_feature(stack: Stack) -> None:
    """Intake only classifies: when its output never matches the schema, the turn goes on as a feature."""
    sid = await create_session(stack, "[fake:turn_badjson] something")

    async def turn_over() -> bool:
        async with get_sessionmaker()() as db:
            s = await db.get(SessionRow, sid)
            return s is not None and s.status in {"idle", "waiting_approval", "failed"}

    await wait_db(turn_over, timeout=120)
    assert not [e for e in await events_of(sid) if e.payload.get("code") == "invalid_model_output"]
    async with get_sessionmaker()() as db:
        intake = (
            await db.execute(select(Run).where(Run.session_id == sid, Run.kind == "intake"))
        ).scalar_one()
        assert intake.steps == 2 and intake.status == "failed"  # one repair call
        executor = (
            (await db.execute(select(Run).where(Run.session_id == sid, Run.kind == "executor")))
            .scalars()
            .all()
        )
        assert len(executor) >= 1  # the build went ahead (the verifier may escalate it)


def ask_models_deps(models: list[str]) -> Callable[[], TurnDeps]:
    """fake_deps with the demo profile's `ask` models replaced (ADR 0037 tests)."""

    def factory() -> TurnDeps:
        file = load_registry_file(BACKEND / "config" / "models.yaml")
        bindings = {profile: dict(roles) for profile, roles in file.role_bindings.items()}
        bindings["fake"]["ask"] = models
        registry = Registry(
            file=file.model_copy(update={"role_bindings": bindings}),
            settings=Settings(LLM_MODE="fake"),
            env={},
        )
        deps = fake_deps()
        deps.client = ModelClient(registry, fake=FakeModel(SCRIPTS))
        return deps

    return factory


async def test_an_ask_answer_lost_to_reasoning_moves_to_the_next_model(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA 2026-12-14: MiniMax reasoned out twice (8k, then 16k tokens) and the chat showed no answer. Now the next ask
    model answers, with a note in the transcript, and no error."""
    monkeypatch.setattr(session_turn, "default_deps", ask_models_deps(["fake-small", "fake-open"]))
    sid = await create_session(stack, "[fake:turn_ask_reasoned] create a simple ludo game", mode="ask")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=60)
    events = await events_of(sid)
    types = [e.type for e in events]
    assert "error" not in types
    switch = next(e.payload for e in events if e.type == "escalation")
    assert (
        switch["action"] == "switch"
        and switch["from_model"] == "fake-small"
        and switch["to_model"] == "fake-open"
    )
    assert "wrote no answer" in switch["reason"]
    runs = [e.payload for e in events if e.type == "run.completed"]
    assert [(r["model_id"], r["outcome"]) for r in runs] == [
        ("fake-small", "error"),
        ("fake-open", "finished"),
    ]
    answer = [e.payload["text"] for e in events if e.type == "message.completed"]
    assert answer == ["Ludo is a race game for four players."]


async def test_an_ask_answer_lost_with_no_other_model_is_an_error(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_turn, "default_deps", ask_models_deps(["fake-small"]))
    sid = await create_session(stack, "[fake:turn_ask_reasoned] create a simple ludo game", mode="ask")
    await wait_db(lambda: _session_status(sid, "failed"), timeout=60)
    events = await events_of(sid)
    errors = [e.payload for e in events if e.type == "error"]
    assert len(errors) == 1 and errors[0]["code"] == "empty_answer" and errors[0]["retryable"]
    assert "reasoning" in errors[0]["message"]
    assert not [e for e in events if e.type in {"message.completed", "escalation"}]


async def test_server_commands_test_review_compact(stack: Stack) -> None:
    """`/test`, `/review` and `/compact` each do their own job (FR-S7): never an intake or an executor run."""
    sid = await create_session(stack, "[fake:turn_ask] Explain the payment flow", mode="ask")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=30)

    async def command(text: str) -> dict[str, Any]:
        before = len(await events_of(sid))
        r = await stack.http.post(f"/api/v1/sessions/{sid}/messages", json={"text": text})
        assert r.status_code == 202, r.text
        await wait_db(lambda: _session_status(sid, "idle"), timeout=60)
        new = (await events_of(sid))[before:]
        assert not [e for e in new if e.type in {"run.started", "routing.decision"}], (
            text
        )  # no intake, no executor
        return next(e.payload for e in new if e.type == "session.summary")

    # /test runs the project's checks with no model: calc.py's add() is wrong, so the test stage fails.
    out = await command("/test")
    assert "failed at the test stage" in out["text"] and "failed" in str(out["tests"])
    stages = [e.payload for e in await events_of(sid) if e.type == "verification.completed"]
    assert stages[-1]["stage"] == "test" and stages[-1]["status"] == "failed"

    # /review: nothing changed yet; then a change is reviewed by the open reviewer.
    assert (await command("/review"))["text"] == "There are no changes in this session to review."
    container = await stack.manager.ensure_session_container(await project_of(sid), sid)
    assert container is not None
    await stack.manager.exec(
        container, ["sh", "-c", "echo '# note' >> calc.py"], workdir=f"/workspace/.worktrees/{sid}"
    )
    text = (await command("/review [fake:turn_review] the new comment"))["text"]
    assert text.startswith("The review found minor points.") and "[minor] calc.py:9 The new comment" in text
    stages = [e.payload for e in await events_of(sid) if e.type == "verification.completed"]
    assert stages[-1]["stage"] == "review" and stages[-1]["status"] == "passed"
    async with get_sessionmaker()() as db:
        reviews = list(
            (
                await db.execute(select(Run).where(Run.session_id == sid, Run.role == "reviewer_lite"))
            ).scalars()
        )
        assert len(reviews) == 1 and reviews[0].model_id == "fake-open"

    # /compact folds every earlier message into the session summary.
    out = await command("/compact")
    assert out["text"].startswith("Compacted ") and "earlier messages" in out["text"]
    async with get_sessionmaker()() as db:
        session = await db.get(SessionRow, sid)
        assert session is not None and session.history_summary and session.history_summary_until is not None


async def project_of(sid: str) -> str:
    async with get_sessionmaker()() as db:
        return str(await db.scalar(select(SessionRow.project_id).where(SessionRow.id == sid)))


# ---------------------------------------------------------------------- endpoints without a worker run
async def test_session_endpoints(stack: Stack) -> None:
    http = stack.http
    # Project must be ready.
    async with get_sessionmaker()() as db:
        db.add(
            Project(
                id="01PROJECTNOTREADY000000001",
                owner_id=(await db.execute(select(User.id))).scalar_one(),
                name="importing",
                source_type="empty",
                volume_name="ca_ws_x",
                status="importing",
            )
        )
        await db.commit()
    r = await http.post("/api/v1/projects/01PROJECTNOTREADY000000001/sessions", json={"text": "hi"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "project_not_ready"
    r = await http.post(
        f"/api/v1/projects/{stack.project_id}/sessions", json={"text": "x", "mentions": ["../etc/passwd"]}
    )
    assert r.status_code == 422

    # Idempotency: the same key gives the same session (on create), the same message and job.
    url, first = (
        f"/api/v1/projects/{stack.project_id}/sessions",
        {"text": "[fake:turn_ask] Explain the payment flow"},
    )
    c1 = await http.post(url, json={**first, "mode": "ask"}, headers={"Idempotency-Key": "new-1"})
    c2 = await http.post(url, json={**first, "mode": "ask"}, headers={"Idempotency-Key": "new-1"})
    assert c1.status_code == c2.status_code == 201, c2.text
    assert (
        c1.json()["session"]["id"] == c2.json()["session"]["id"]
        and c1.json()["job_id"] == c2.json()["job_id"]
    )
    sid = c1.json()["session"]["id"]
    await wait_db(lambda: _session_status(sid, "idle"), timeout=30)
    body = {"text": "[fake:turn_ask] /ask and the tests?"}
    r1 = await http.post(f"/api/v1/sessions/{sid}/messages", json=body, headers={"Idempotency-Key": "k-1"})
    r2 = await http.post(f"/api/v1/sessions/{sid}/messages", json=body, headers={"Idempotency-Key": "k-1"})
    assert r1.status_code == r2.status_code == 202 and r1.json() == r2.json()
    await wait_db(lambda: _session_status(sid, "idle"), timeout=30)
    msgs = (await http.get(f"/api/v1/sessions/{sid}/messages", params={"limit": 2})).json()
    assert len(msgs["items"]) == 2 and msgs["next_cursor"]
    assert msgs["items"][0]["role"] == "assistant"
    older = (
        await http.get(f"/api/v1/sessions/{sid}/messages", params={"cursor": msgs["next_cursor"]})
    ).json()
    assert older["items"][0]["role"] == "user" and older["items"][-1]["role"] == "user"
    assert older["next_cursor"] is None
    assert len({m["id"] for m in msgs["items"] + older["items"]}) == len(msgs["items"]) + len(older["items"])

    # Busy: a queued turn blocks a second message.
    async with get_sessionmaker()() as db:
        await queue.enqueue(
            db,
            "run_session_turn",
            {"session_id": "none"},
            session_id=sid,
            run_after=datetime.now(UTC) + timedelta(hours=1),
        )
    r = await http.post(f"/api/v1/sessions/{sid}/messages", json={"text": "more"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "session_busy"
    r = await http.post(f"/api/v1/sessions/{sid}/stop")
    assert r.json()["status"] == "stopped"
    r = await http.post(f"/api/v1/sessions/{sid}/messages", json={"text": "/plan"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "empty_message"

    # Rename, search, list, delete.
    r = await http.patch(
        f"/api/v1/sessions/{sid}", json={"title": "  Payments question ", "policy": "open_only"}
    )
    assert (
        r.status_code == 200
        and r.json()["title"] == "Payments question"
        and r.json()["policy"] == "open_only"
    )
    other = await create_session(stack, "[fake:turn_ask] unrelated", mode="ask")
    await wait_db(lambda: _session_status(other, "idle"), timeout=30)
    found = (await http.get("/api/v1/sessions", params={"query": "payments"})).json()
    assert [s["id"] for s in found["items"]] == [sid] and found["items"][0]["project_name"] == "calc"
    assert (await http.get("/api/v1/sessions", params={"query": "100%_"})).json()["items"] == []
    listed = (await http.get(f"/api/v1/projects/{stack.project_id}/sessions", params={"limit": 1})).json()
    assert len(listed["items"]) == 1 and listed["next_cursor"]
    tasks = (await http.get(f"/api/v1/sessions/{sid}/tasks")).json()
    assert tasks == []  # ask turns make no tasks

    r = await http.delete(f"/api/v1/sessions/{sid}")
    assert r.status_code == 204
    assert (await http.get(f"/api/v1/sessions/{sid}")).status_code == 404
    await wait_db(lambda: _job_done("cleanup_session"), timeout=60)
    assert await session_volumes(stack.manager, sid) == []


async def _job_done(kind: str) -> bool:
    async with get_sessionmaker()() as db:
        return "done" in set((await db.execute(select(Job.status).where(Job.kind == kind))).scalars())
