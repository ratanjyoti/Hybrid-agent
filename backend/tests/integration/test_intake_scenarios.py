# ruff: noqa: F811 - pytest injects the imported `stack` fixture by parameter name
"""ADR 0029: the repository-aware intake through the real API, worker loop and sandbox (FakeModel answers).

- the code analysis corrects the first look: type, files, risk, and so the route
- the rules drop a plan that the code shows is not needed
- a small, low-risk change skips the analysis (also asserted by `test_session_flow`'s build turn)

Run in the worker service: `docker compose run --rm --no-deps worker pytest tests/integration/test_intake_scenarios.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from app.db.models import Plan, RoutingDecision, Run, Task
from app.db.session import get_sessionmaker
from tests.integration.test_session_flow import (  # noqa: F401 - `stack` is a fixture
    Stack,
    _session_status,
    create_session,
    stack,
    wait_db,
)

pytestmark = [pytest.mark.integration, pytest.mark.docker]


async def _rows(model: Any, *where: Any) -> list[Any]:
    async with get_sessionmaker()() as db:
        return list((await db.execute(select(model).where(*where))).scalars())


async def test_analysis_corrects_the_first_look_and_the_route(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:intake_corrects] make add() return the sum")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    [task] = await _rows(Task, Task.session_id == sid)
    # The analysis, checked against the worktree: ghost.py and ../outside.py are dropped, ./tests/... is cleaned.
    assert task.type == "bugfix" and task.est_files == 2 and task.risk_tags == ["auth"]
    assert task.files_hint == ["calc.py", "tests/test_calc.py"] and task.cross_module is False
    assert task.title == "Fix add() in calc.py so it returns the sum" and task.status == "passed"
    [decision] = await _rows(RoutingDecision, RoutingDecision.task_id == task.id)
    assert decision.rule_id == "R2-risky"  # the triage alone would have sent it to the open executor
    runs = await _rows(Run, Run.session_id == sid)
    analysis = [r for r in runs if r.kind == "intake_analysis"]
    assert len(analysis) == 1 and analysis[0].role == "intake_analyst" and analysis[0].status == "completed"
    assert analysis[0].task_id is None  # it runs before the task exists


async def test_rules_drop_a_plan_the_code_does_not_need(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:intake_noplan] rework the calculator so add() works")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    assert await _rows(Plan, Plan.session_id == sid) == []
    runs = await _rows(Run, Run.session_id == sid)
    assert not [r for r in runs if r.kind == "planner"]
    [task] = await _rows(Task, Task.session_id == sid)
    assert task.plan_id is None and task.type == "bugfix" and task.est_files == 1 and task.status == "passed"
