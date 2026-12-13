# ruff: noqa: F811 - pytest injects the imported `stack` fixture by parameter name
"""ADR 0028: the cost ladder through the real API, worker loop and sandbox (demo models). A small task goes from the
free open model to the cheap model (Claude Haiku in the hybrid profile) before the frontier executor, with no advisor
call, and a task whose open models are all parked at the start goes to the cheap model instead of failing.

Run in the worker service: `docker compose run --rm worker pytest tests/integration/test_cost_ladder.py`.
"""

from __future__ import annotations

import pytest

from app.agent import session_turn
from app.agent.session_turn import TurnDeps
from app.db.models import Escalation, Run
from app.registry.registry import HealthState
from tests.integration.test_m7_scenarios import _calc, _db_rows, _task
from tests.integration.test_session_flow import (  # noqa: F401 - `stack` is a fixture
    Stack,
    _session_status,
    create_session,
    events_of,
    fake_deps,
    stack,
    wait_db,
)

pytestmark = [pytest.mark.integration, pytest.mark.docker]


async def _runs(task_id: str) -> list[tuple[str, str]]:
    runs = await _db_rows(Run, Run.task_id == task_id, Run.kind == "executor", order=Run.started_at)
    return [(r.role, r.model_id) for r in runs]


async def _escalations(task_id: str) -> list[tuple[str, str | None, str | None]]:
    rows = await _db_rows(Escalation, Escalation.task_id == task_id, order=Escalation.created_at)
    return [(e.trigger, e.from_model, e.to_model) for e in rows]


async def test_small_task_goes_open_then_cheap_then_frontier(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m28_cheap] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-frontier"
    assert await _runs(task.id) == [
        ("open_executor", "fake-open"),
        ("cheap_executor", "fake-small"),
        ("frontier_executor", "fake-frontier"),
    ]
    assert await _escalations(task.id) == [
        ("E2", "fake-open", "fake-small"),
        ("E2", "fake-small", "fake-frontier"),
    ]
    # No advisor call on the way: the cheap model takes the advisor's place for small tasks.
    assert await _db_rows(Run, Run.task_id == task.id, Run.kind == "advisor") == []
    events = await events_of(sid)
    reasons = [e.payload["reason"] for e in events if e.type == "escalation"]
    assert "first the cheap model (small task)" in reasons[0], reasons
    assert "return a + b" in await _calc(stack, sid)


async def test_small_task_with_its_open_model_down_is_done_by_the_cheap_model(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m28_cheap_down] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-small"
    assert await _runs(task.id) == [("open_executor", "fake-open"), ("cheap_executor", "fake-small")]
    assert await _escalations(task.id) == [("E7", "fake-open", "fake-small")]
    assert await _db_rows(Run, Run.task_id == task.id, Run.kind == "advisor") == []
    assert "return a + b" in await _calc(stack, sid)


async def test_no_open_model_at_the_start_goes_to_the_cheap_model(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E9: before ADR 0028 the task failed with "No model is available for the open_executor role"."""
    from datetime import UTC, datetime, timedelta

    def open_parked() -> TurnDeps:
        deps = fake_deps()
        until = datetime.now(UTC) + timedelta(minutes=10)
        deps.client.health.states["fake-open"] = HealthState("unhealthy", until)  # type: ignore[attr-defined]
        return deps

    monkeypatch.setattr(session_turn, "default_deps", open_parked)
    sid = await create_session(stack, "[fake:m28_no_open] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-small"
    assert await _runs(task.id) == [("cheap_executor", "fake-small")]
    assert await _escalations(task.id) == [("E9", None, "fake-small")]
    events = await events_of(sid)
    esc = next(e.payload for e in events if e.type == "escalation")
    assert "no open model is reachable" in esc["reason"]
    assert "return a + b" in await _calc(stack, sid)


async def test_a_small_task_runs_without_a_plan(stack: Stack) -> None:
    """ADR 0030: the intake asked for a plan, but the task is small: no planner run, no plan to approve."""
    from app.db.models import Plan

    sid = await create_session(stack, "[fake:m30_small_noplan] make add() add")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.plan_id is None
    assert await _db_rows(Plan, Plan.session_id == sid) == []
    assert await _db_rows(Run, Run.session_id == sid, Run.role.in_(["planner", "planner_deep"])) == []
    assert await _runs(task.id) == [("open_executor", "fake-open")]
    assert "return a + b" in await _calc(stack, sid)
