"""M4 acceptance: the executor loop with the FakeModel against a real sandbox and the real database.

Scenarios (plan section 14): (1) quick edit, tests pass; (4) loop, E4; (8) cancel mid-command. Plus the event
contract (plan 4.6) and identical cache-prefix bytes across two tasks (plan 5.7).
Run in the worker service: `docker compose run --rm worker pytest tests/integration/test_agent_scenarios.py`.
"""

from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.context import ProjectContextCache, TaskBrief, build_messages, task_message
from app.agent.loop import OutcomeKind
from app.agent.runner import ExecutorJob, RunReport, SandboxHandle, run_executor
from app.agent.store import DbRunStore
from app.agent.tools.specs import tools_for
from app.core.ids import new_id
from app.core.settings import Settings
from app.db.models import Event, LlmCall, Message, Project, Run, Task, User
from app.db.models import Session as SessionRow
from app.db.models import ToolCall as ToolCallRow
from app.events.writer import EVENT_FIELDS, EventWriter
from app.llm.client import LlmRequest, ModelClient
from app.llm.fake import FakeModel
from app.registry.registry import Registry
from app.registry.schema import Budget, load_registry_file, load_routing_file
from app.sandbox.detect import VerifyConfig
from app.sandbox.manager import SandboxManager, session_container_name
from app.sandbox.workspace import Workspace
from tests.support.docker_vercel import make_manager

pytestmark = [pytest.mark.integration, pytest.mark.docker]

BACKEND = Path(__file__).resolve().parents[2]
CONFIG = BACKEND / "config"
REGISTRY_FILE = load_registry_file(CONFIG / "models.yaml")
DEFAULTS = load_routing_file(CONFIG / "routing.yaml").defaults
SCRIPTS = [BACKEND / "app" / "llm" / "fake_scripts", BACKEND / "tests" / "fixtures" / "fake_scripts"]
BUDGET = Budget(max_steps=40, max_attempts=2, max_usd=Decimal("0.15"))

FILES = {
    "README.md": "# Calc\n\nA tiny calculator.\n",
    "calc.py": "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n",
    "tests/__init__.py": "",
    "tests/test_calc.py": (
        "import unittest\n\nfrom calc import add, mul\n\n\nclass CalcTest(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
        "    def test_mul(self):\n        self.assertEqual(mul(2, 3), 6)\n"
    ),
    ".env": "SECRET_TOKEN=do-not-show\n",
    ".agent/agent.yaml": (
        'test: ["python -m unittest discover -s tests -t . -v"]\ntest_narrow: "python -m unittest -v {target}"\n'
    ),
}


class RecordingSink:
    """The real event writer, plus an in-memory copy so a test can wait for an event."""

    def __init__(self, inner: EventWriter) -> None:
        self.inner = inner
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.changed = asyncio.Event()

    async def emit(self, event_type: str, payload: dict[str, Any]) -> int:
        seq = await self.inner.emit(event_type, payload)
        self.events.append((event_type, payload))
        self.changed.set()
        return seq

    async def wait_for(self, pred: Any, timeout: float = 30) -> None:
        async def _wait() -> None:
            while not any(pred(t, p) for t, p in self.events):
                self.changed.clear()
                await self.changed.wait()

        await asyncio.wait_for(_wait(), timeout)


@dataclass
class Env:
    manager: SandboxManager
    workspace: Workspace
    project_id: str
    session_id: str
    task_id: str
    container: Any
    root: str
    verify: VerifyConfig


def _zip(tmp_path: Path) -> Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in FILES.items():
            zf.writestr(name, text)
    path = tmp_path / "calc.zip"
    path.write_bytes(buf.getvalue())
    return path


@pytest.fixture
async def env(db: AsyncSession, tmp_path: Path) -> AsyncIterator[Env]:
    manager = make_manager()
    project_id = new_id()
    ws = Workspace(manager, project_id)
    result = await ws.import_zip(str(_zip(tmp_path)))
    assert result.verify.test, result.verify
    user = User(email="agent-test@example.com", password_hash="x")
    db.add(user)
    await db.flush()
    db.add(
        Project(
            id=project_id,
            owner_id=user.id,
            name="calc",
            source_type="zip",
            volume_name=ws.volume,
            status="ready",
            settings={"verify_detected": result.verify.to_dict()},
        )
    )
    session_id = new_id()
    db.add(SessionRow(id=session_id, project_id=project_id))
    await db.flush()
    container = await manager.ensure_session_container(project_id, session_id)
    info = await ws.create_worktree(container, session_id)
    session = await db.get(SessionRow, session_id)
    assert session is not None
    session.worktree_path, session.branch, session.base_commit = info.path, info.branch, info.base_commit
    task = Task(session_id=session_id, seq=1, title="Fix add()", type="bugfix")
    db.add(task)
    await db.commit()
    try:
        yield Env(manager, ws, project_id, session_id, task.id, container, info.path, result.verify)
    finally:
        await manager.remove_container(session_container_name(session_id))
        await manager.remove_volume(ws.volume)


def fake_client() -> ModelClient:
    registry = Registry(file=REGISTRY_FILE, settings=Settings(LLM_MODE="fake"), env={})
    return ModelClient(registry, fake=FakeModel(SCRIPTS))


async def run(env: Env, title: str, sink: RecordingSink, cancel: asyncio.Event | None = None) -> RunReport:
    job = ExecutorJob(
        session_id=env.session_id,
        project_id=env.project_id,
        task_id=env.task_id,
        role="open_executor",
        task=TaskBrief(title=title, description="add(2, 3) returns -1 instead of 5.", files_hint=["calc.py"]),
        budget=BUDGET,
    )
    return await run_executor(
        job,
        SandboxHandle(env.manager, env.container, env.root, env.verify),
        client=fake_client(),
        events=sink,
        store=DbRunStore(),
        cancel=cancel or asyncio.Event(),
        defaults=DEFAULTS,
        context_cache=ProjectContextCache(),
    )


async def stored_events(db: AsyncSession, session_id: str) -> list[Event]:
    return list(
        (await db.execute(select(Event).where(Event.session_id == session_id).order_by(Event.seq))).scalars()
    )


def assert_contract(events: list[Event]) -> None:
    assert [e.seq for e in events] == list(range(1, len(events) + 1))  # gap-free, ordered
    for e in events:
        missing = [f for f in EVENT_FIELDS[e.type] if f not in e.payload]
        assert not missing, (e.type, missing)
    started = {e.payload["call_id"] for e in events if e.type == "tool.started"}
    completed = [e.payload["call_id"] for e in events if e.type == "tool.completed"]
    assert sorted(completed) == sorted(started)  # every started tool completes exactly once
    pos = {e.payload["call_id"]: i for i, e in enumerate(events) if e.type == "tool.started"}
    for i, e in enumerate(events):
        if e.type in {"tool.output", "tool.completed"}:
            assert pos[e.payload["call_id"]] < i  # output and completion follow the start
    assert events[0].type == "run.started" and events[-1].type == "run.completed"


def is_subsequence(expected: list[str], actual: list[str]) -> bool:
    it = iter(actual)
    return all(t in it for t in expected)


async def test_scenario_1_quick_edit_tests_pass(env: Env, db: AsyncSession) -> None:
    sink = RecordingSink(EventWriter(env.session_id))
    report = await run(env, "[fake:scenario_quick_edit] Fix add()", sink)
    assert report.outcome.kind == OutcomeKind.FINISHED, report.outcome
    assert report.outcome.summary.startswith("Fixed add()")

    # git state: calc.py fixed in the session worktree only; nothing committed yet (checkpoints come with M7)
    cat = await env.manager.exec(env.container, ["cat", "calc.py"], workdir=env.root)
    assert "return a + b" in cat.stdout
    status = await env.manager.exec(env.container, ["git", "status", "--porcelain"], workdir=env.root)
    assert status.stdout.strip() == "M calc.py"
    main = await env.manager.exec(env.container, ["cat", "/workspace/repo/calc.py"])
    assert "return a - b" in main.stdout

    events = await stored_events(db, env.session_id)
    assert_contract(events)
    types = [e.type for e in events]
    assert is_subsequence(
        [
            "run.started",
            "message.delta",
            "message.completed",
            "tool.started",
            "tool.completed",
            "todo.updated",
            "file.changed",
            "tool.started",
            "tool.output",
            "tool.completed",
            "cost.updated",
            "run.completed",
        ],
        types,
    ), types
    changed = [e.payload for e in events if e.type == "file.changed"]
    assert len(changed) == 1
    diff = changed[0].pop("diff")
    call_id = changed[0].pop("call_id")
    assert changed == [
        {"path": "calc.py", "change": "modified", "additions": 1, "deletions": 1, "run_id": report.run_id}
    ]
    assert call_id.startswith("call_") and "+    return a + b" in diff
    by_tool = {e.payload["tool"]: e.payload for e in events if e.type == "tool.completed"}
    assert by_tool["run_tests"]["status"] == "ok" and "2 passed, 0 failed" in by_tool["run_tests"]["summary"]
    assert by_tool["str_replace"]["summary"] == "Edited calc.py (+1 -1)"
    done = events[-1].payload
    assert done["outcome"] == "finished" and done["steps"] == 4 and done["model_id"] == "fake-open"

    # database rows
    run_row = await db.get(Run, report.run_id)
    assert run_row is not None and run_row.status == "completed" and run_row.steps == 4
    assert run_row.model_id == "fake-open" and run_row.kind == "executor" and run_row.cost_usd > 0
    calls = (
        await db.execute(select(func.count()).select_from(LlmCall).where(LlmCall.run_id == run_row.id))
    ).scalar()
    assert calls == 4
    tools = (
        await db.execute(
            select(ToolCallRow.tool, ToolCallRow.status)
            .where(ToolCallRow.run_id == run_row.id)
            .order_by(ToolCallRow.step, ToolCallRow.created_at)
        )
    ).all()
    assert sorted(t for t, _ in tools) == sorted(
        ["search", "read_file", "todo_write", "str_replace", "run_tests", "finish"]
    )
    assert all(s == "ok" for _, s in tools)
    texts = (
        (await db.execute(select(Message.content).where(Message.session_id == env.session_id)))
        .scalars()
        .all()
    )
    assert [t["text"] for t in texts] == [
        "Looking at the code first.",
        "add() subtracts instead of adding. Fixing it.",
    ]
    session = await db.get(SessionRow, env.session_id)
    assert session is not None
    await db.refresh(session)
    assert session.cost_usd == run_row.cost_usd and session.est_frontier_cost_usd > session.cost_usd
    assert session.last_seq == len(events)


async def test_scenario_4_loop_is_detected(env: Env, db: AsyncSession) -> None:
    sink = RecordingSink(EventWriter(env.session_id))
    report = await run(env, "[fake:loop] Look at the readme", sink)
    assert report.outcome.kind == OutcomeKind.LOOP
    assert "read_file was called 3 times" in (report.outcome.reason or "")
    events = await stored_events(db, env.session_id)
    assert_contract(events)
    assert events[-1].payload["outcome"] == "loop" and events[-1].payload["steps"] == 3
    run_row = await db.get(Run, report.run_id)
    assert run_row is not None and run_row.status == "failed" and run_row.outcome == "loop"


async def test_scenario_8_cancel_mid_command(env: Env, db: AsyncSession) -> None:
    sink = RecordingSink(EventWriter(env.session_id))
    cancel = asyncio.Event()
    task = asyncio.create_task(run(env, "[fake:cancel] Run the slow command", sink, cancel))
    await sink.wait_for(lambda t, p: t == "tool.started" and p["tool"] == "bash")
    for _ in range(50):  # wait until the command is really running
        ps = await env.manager.exec(env.container, ["pgrep", "-f", "sleep 100"])
        if ps.exit_code == 0:
            break
        await asyncio.sleep(0.1)
    assert ps.exit_code == 0
    stopped_at = time.monotonic()
    cancel.set()
    report = await asyncio.wait_for(task, timeout=20)
    elapsed = time.monotonic() - stopped_at
    assert report.outcome.kind == OutcomeKind.CANCELLED
    assert elapsed < 5, elapsed
    ps = await env.manager.exec(env.container, ["pgrep", "-f", "sleep 100"])
    assert ps.exit_code == 1, ps.stdout  # the process group is gone
    events = await stored_events(db, env.session_id)
    assert_contract(events)
    bash_done = [e.payload for e in events if e.type == "tool.completed" and e.payload["tool"] == "bash"]
    assert bash_done[0]["status"] == "cancelled"
    assert events[-1].payload["outcome"] == "cancelled"
    run_row = await db.get(Run, report.run_id)
    assert run_row is not None and run_row.status == "cancelled"


async def test_tools_against_the_sandbox(env: Env, db: AsyncSession) -> None:
    sink = RecordingSink(EventWriter(env.session_id))
    report = await run(env, "[fake:tools_tour] Tour", sink)
    assert report.outcome.kind == OutcomeKind.FINISHED, report.outcome
    rows = (
        (
            await db.execute(
                select(ToolCallRow)
                .where(ToolCallRow.run_id == report.run_id)
                .order_by(ToolCallRow.step, ToolCallRow.created_at)
            )
        )
        .scalars()
        .all()
    )
    out = {(r.tool, json.dumps(r.args, sort_keys=True)): r for r in rows}

    def row(tool: str, **args: Any) -> ToolCallRow:
        return out[(tool, json.dumps(args, sort_keys=True))]

    listing = row("list_dir", path=".", depth=2).output_excerpt
    assert "calc.py" in listing and "tests/" in listing and ".git" not in listing
    assert "add" in row("repo_map").output_excerpt
    assert "calc.py:2:    return a - b" in row("search", pattern="return a", regex=False).output_excerpt
    assert row("search", pattern="SECRET").output_excerpt == "No matches."  # .env is not searched
    not_read = row("write_file", path="README.md", content="overwritten\n")
    assert not_read.status == "error" and "not_read" in not_read.output_excerpt
    created = row("write_file", path="notes/todo.txt", content="one\ntwo\n")
    assert created.output_excerpt.startswith("Created notes/todo.txt (+2 -0)")
    made = row("bash", command="echo x > made_by_bash.txt && echo done")
    assert made.status == "ok" and made.exit_code == 0 and "done" in made.output_excerpt
    denied = row("bash", command="sudo ls")
    assert denied.status == "denied" and "blocked by policy" in denied.output_excerpt
    secret = row("read_file", path=".env")
    assert (
        secret.status == "error"
        and "secret" in secret.output_excerpt
        and "do-not-show" not in secret.output_excerpt
    )
    outside = row("read_file", path="../../repo/calc.py")
    assert outside.status == "error" and "outside the project" in outside.output_excerpt
    diff = row("git_diff").output_excerpt
    assert "notes/todo.txt" in diff and "made_by_bash.txt" in diff and "do-not-show" not in diff
    narrow = row("run_tests", target="tests.test_calc.CalcTest.test_mul")
    assert narrow.status == "ok" and "1 passed, 0 failed" in narrow.output_excerpt

    events = await stored_events(db, env.session_id)
    assert_contract(events)
    changes = sorted((e.payload["path"], e.payload["change"]) for e in events if e.type == "file.changed")
    assert changes == [("made_by_bash.txt", "added"), ("notes/todo.txt", "added")]


async def test_cache_prefix_bytes_identical_across_two_tasks(env: Env) -> None:
    """Parts 1-2 of the layout and the tool list are byte-identical for two tasks (plan 5.7)."""
    registry = Registry(
        file=REGISTRY_FILE, settings=Settings(LLM_MODE="live"), env={"ANTHROPIC_API_KEY": "x"}
    )
    client = ModelClient(registry)
    selection = registry.select("frontier_executor")
    assert selection.endpoint.id == "anthropic-sonnet-5-5"
    sent = []
    for title in ("Fix add()", "Add a subtract() function"):
        # a fresh cache each time: the context is rebuilt from the sandbox, so this also proves it is deterministic
        project_context = await ProjectContextCache().get(env.manager, env.container, env.root, env.verify)
        messages = build_messages("frontier_executor", project_context, task_message(TaskBrief(title=title)))
        kwargs = client.request_kwargs(
            selection,
            LlmRequest(role="frontier_executor", messages=messages, tools=tools_for("frontier_executor")),
        )
        sent.append(kwargs)
    a, b = sent
    prefix = [
        json.dumps({"tools": k["tools"], "messages": k["messages"][:2]}, sort_keys=True).encode()
        for k in sent
    ]
    assert prefix[0] == prefix[1]
    assert a["messages"][2] != b["messages"][2]
    for part in a["messages"][:2]:
        assert part["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in json.dumps(a["messages"][2])
    assert [t["function"]["name"] for t in a["tools"]] == sorted(t["function"]["name"] for t in a["tools"])
    context_text = a["messages"][1]["content"][-1]["text"]
    assert "# Calc" in context_text and "calc.py" in context_text and "unittest" in context_text
