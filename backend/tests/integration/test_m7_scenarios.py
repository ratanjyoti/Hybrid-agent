# ruff: noqa: F811 - pytest injects the imported `stack` fixture by parameter name
"""M7 acceptance: FakeModel scenarios 2, 3, 5, 6 and 7 (plan section 14) through the real API, worker loop and sandbox,
plus Stop -> Retry with the rescue model. Each asserts events, DB rows (routing decisions, escalations, verifications)
and git state.

Run in the worker service: `docker compose run --rm worker pytest tests/integration/test_m7_scenarios.py`.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.core.settings import get_settings
from app.db.models import Approval, Escalation, Job, Plan, RoutingDecision, Run, Task, Verification
from app.sandbox.manager import session_container_name
from app.sandbox.workspace import worktree_path
from tests.integration.test_session_flow import (  # noqa: F401 - `stack` is a fixture
    Stack,
    _session_status,
    create_session,
    events_of,
    stack,
    wait_db,
)

pytestmark = [pytest.mark.integration, pytest.mark.docker]


async def _db_rows(model: Any, *where: Any, order: Any = None) -> list[Any]:
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as db:
        stmt = select(model).where(*where)
        if order is not None:
            stmt = stmt.order_by(order)
        return list((await db.execute(stmt)).scalars())


async def _task(sid: str) -> Task:
    rows = await _db_rows(Task, Task.session_id == sid, order=Task.seq)
    assert len(rows) == 1, rows
    return rows[0]


async def _calc(stack: Stack, sid: str) -> str:
    container = await stack.manager.get_container(session_container_name(sid))
    assert container is not None
    res = await stack.manager.exec(container, ["cat", "calc.py"], workdir=worktree_path(sid))
    return res.stdout


async def _git_log(stack: Stack, sid: str) -> list[str]:
    container = await stack.manager.get_container(session_container_name(sid))
    assert container is not None
    res = await stack.manager.exec(container, ["git", "log", "--format=%s"], workdir=worktree_path(sid))
    return res.stdout.splitlines()


async def test_scenario_2_tests_fail_reflect_pass(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_reflect] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=60)
    task = await _task(sid)
    assert task.status == "passed" and task.attempts == 2 and task.model_id == "fake-open"
    runs = await _db_rows(Run, Run.task_id == task.id, Run.kind == "executor")
    assert len(runs) == 1  # E1 reflects inside the same run
    verifs = await _db_rows(Verification, Verification.task_id == task.id, order=Verification.created_at)
    assert [(v.stage, v.status) for v in verifs] == [("test", "failed"), ("test", "passed")]
    assert verifs[0].failing_tests and verifs[0].signature and verifs[0].run_id == runs[0].id
    assert await _db_rows(Escalation, Escalation.task_id == task.id) == []
    decisions = await _db_rows(RoutingDecision, RoutingDecision.task_id == task.id)
    assert [d.rule_id for d in decisions] == ["R9-default"]
    # The feedback went to the model as a user message, and the checkpoint holds the fix.
    events = await events_of(sid)
    completed = [e.payload for e in events if e.type == "verification.completed"]
    assert [c["status"] for c in completed] == ["failed", "passed"]
    assert "return a + b" in await _calc(stack, sid)
    assert (await _git_log(stack, sid))[0] == "agent: Fix the calculator"
    assert task.checkpoint_commit


async def test_scenario_3_same_signature_twice_escalates_to_frontier(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_escalate] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-frontier"
    runs = await _db_rows(Run, Run.task_id == task.id, Run.kind == "executor", order=Run.started_at)
    assert [(r.role, r.model_id) for r in runs] == [
        ("open_executor", "fake-open"),
        ("frontier_executor", "fake-frontier"),
    ]
    handoff = runs[1].handoff_in
    assert handoff and handoff["trigger"] == "E2" and handoff["from_model"] == "fake-open"
    assert len(handoff["signatures_seen"]) == 1 and handoff["last_verification"]["stage"] == "test"
    escs = await _db_rows(Escalation, Escalation.task_id == task.id)
    assert [(e.trigger, e.from_model, e.to_model) for e in escs] == [("E2", "fake-open", "fake-frontier")]
    assert escs[0].from_run_id == runs[0].id and escs[0].to_run_id == runs[1].id
    decisions = await _db_rows(RoutingDecision, RoutingDecision.task_id == task.id)
    assert [d.rule_id for d in decisions] == ["R9-default"]
    sigs = [v.signature for v in await _db_rows(Verification, Verification.task_id == task.id) if v.signature]
    assert len(sigs) == 2 and sigs[0] == sigs[1]  # the same error twice
    events = await events_of(sid)
    esc = next(e.payload for e in events if e.type == "escalation")
    assert esc["trigger"] == "E2" and esc["to_model"] == "fake-frontier"
    assert "return a + b" in await _calc(stack, sid)


async def test_scenario_5_plan_approve_three_tasks(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_plan] improve the calculator")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=60)
    plan = (await stack.http.get(f"/api/v1/sessions/{sid}/plan")).json()
    assert plan["status"] == "draft" and [t["id"] for t in plan["tasks"]] == ["t1", "t2", "t3"]
    assert plan["adrs"][0]["title"] == "Keep calc.py as one module"
    events = await events_of(sid)
    proposed = next(e.payload for e in events if e.type == "plan.proposed")
    assert proposed["plan_id"] == plan["id"] and len(proposed["tasks"]) == 3
    # Planner JSON is not shown as an assistant message.
    assert not any(e.type == "message.completed" and "spec_md" in e.payload["text"] for e in events)

    r = await stack.http.post(f"/api/v1/plans/{plan['id']}/approve", json={})
    assert r.status_code == 202, r.text
    r2 = await stack.http.post(f"/api/v1/plans/{plan['id']}/approve", json={})
    assert r2.status_code == 409
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)

    tasks = (await stack.http.get(f"/api/v1/sessions/{sid}/tasks")).json()
    assert [(t["key"], t["status"]) for t in tasks] == [("t1", "passed"), ("t2", "passed"), ("t3", "passed")]
    assert all(t["plan_id"] == plan["id"] and t["model_id"] and Decimal(t["cost_usd"]) > 0 for t in tasks)
    assert [t["rule_id"] for t in tasks] == ["R9-default", "R9-default", "R3-utility"]
    assert [t["model_id"] for t in tasks] == ["fake-open", "fake-open", "fake-small"]
    detail = (await stack.http.get(f"/api/v1/sessions/{sid}/tasks/{tasks[1]['id']}")).json()
    assert [v["stage"] for v in detail["verifications"]] == ["test", "acceptance"]
    assert all(v["status"] == "passed" for v in detail["verifications"])
    assert detail["reason"] and detail["runs"][0]["model_id"] == "fake-open"
    log = await _git_log(stack, sid)
    assert log[:3] == ["agent: Document usage", "agent: Add sub()", "agent: Fix add()"]
    events = await events_of(sid)
    assert any(e.type == "plan.decided" and e.payload["status"] == "approved" for e in events)
    summary = [e.payload for e in events if e.type == "session.summary"][-1]
    assert summary["plan_tasks"] == {"passed": 3}
    plans = await _db_rows(Plan, Plan.session_id == sid)
    assert plans[0].status == "approved"


async def test_plan_edit_and_reject(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_plan] improve the calculator")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=60)
    plan = (await stack.http.get(f"/api/v1/sessions/{sid}/plan")).json()
    r = await stack.http.post(f"/api/v1/plans/{plan['id']}/reject", json={"feedback": ""})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    await wait_db(lambda: _session_status(sid, "idle"), timeout=10)
    assert (await stack.http.get(f"/api/v1/sessions/{sid}/plan")).json()["status"] == "rejected"


async def test_concurrent_plan_decisions_start_one_turn(stack: Stack) -> None:
    """A double click (or two tabs) on Approve and Reject at once: one wins, the others get 409, one turn runs."""
    sid = await create_session(stack, "[fake:m7_plan] improve the calculator")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=60)
    plan = (await stack.http.get(f"/api/v1/sessions/{sid}/plan")).json()
    url = f"/api/v1/plans/{plan['id']}"
    replies = await asyncio.gather(
        stack.http.post(f"{url}/approve", json={}),
        stack.http.post(f"{url}/approve", json={}),
        stack.http.post(f"{url}/reject", json={"feedback": ""}),
    )
    codes = sorted(r.status_code for r in replies)
    assert codes.count(409) == 2 and codes[0] in {200, 202}, [r.text for r in replies]
    assert all(
        r.json()["error"]["code"] in {"plan_decided", "session_busy"} for r in replies if r.status_code == 409
    )
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    jobs = await _db_rows(Job, Job.session_id == sid, Job.kind == "run_session_turn")
    tasks = await _db_rows(Task, Task.plan_id == plan["id"])
    if codes[0] == 202:  # approve won: one plan turn, the three tasks once
        assert len(jobs) == 2 and len(tasks) == 3
    else:  # reject won: no plan turn, no tasks
        assert len(jobs) == 1 and tasks == []


async def test_scenario_6_plan_conflict_replans(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_replan] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.title == "Make add() return the sum" and task.hard
    assert task.model_id == "fake-open"  # ADR 0013: hard work is advised, not handed to the frontier executor
    escs = await _db_rows(Escalation, Escalation.task_id == task.id)
    assert [(e.trigger, e.to_model) for e in escs] == [("E3", "planner")]
    decisions = await _db_rows(
        RoutingDecision, RoutingDecision.task_id == task.id, order=RoutingDecision.created_at
    )
    assert [d.rule_id for d in decisions] == ["R9-default", "R5-hard"]
    runs = await _db_rows(Run, Run.task_id == task.id, order=Run.started_at)
    assert [(r.kind, r.role, r.model_id) for r in runs] == [
        ("executor", "open_executor", "fake-open"),
        ("planner", "planner", "fake-frontier"),
        ("advisor", "advisor", "fake-frontier"),
        ("executor", "open_executor", "fake-open"),
        # ADR 0016: the logic check's contract, on the deep checker because a review is required; the script has no
        # contract steps, so the FakeModel finds nothing to test and the check ends there.
        ("logic_contract", "checker_deep", "fake-frontier"),
        # required after advised hard work, on the frontier reviewer
        ("reviewer", "reviewer", "fake-frontier"),
    ]
    stages = [v.stage for v in await _db_rows(Verification, Verification.task_id == task.id)]
    assert "acceptance" in stages


async def test_scenario_7_budget_reached_stops(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "TASK_BUDGET_USD", Decimal("0.0000001"))
    sid = await create_session(stack, "[fake:m7_budget] fix the calculator")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=60)
    task = await _task(sid)
    assert task.status == "failed"
    events = await events_of(sid)
    err = next(e.payload for e in events if e.type == "error")
    assert err["code"] == "budget_reached" and err["budget"] == "task"
    assert Decimal(err["limit_usd"]) > 0 and Decimal(err["spent_usd"]) >= Decimal(err["limit_usd"])
    assert await _db_rows(Escalation, Escalation.task_id == task.id) == []  # a budget stop does not escalate
    runs = await _db_rows(Run, Run.task_id == task.id, Run.kind == "executor")
    assert len(runs) == 1 and runs[0].steps == 1
    approval = (await _db_rows(Approval, Approval.session_id == sid))[0]
    assert approval.kind == "task_failed" and approval.payload["options"] == ["retry", "stop"]
    r = await stack.http.post(f"/api/v1/approvals/{approval.id}", json={"decision": "skip"})
    assert r.status_code == 400  # no skip outside a plan
    r = await stack.http.post(f"/api/v1/approvals/{approval.id}", json={"decision": "stop"})
    assert r.status_code == 200 and r.json()["status"] == "denied"
    await wait_db(lambda: _session_status(sid, "idle"), timeout=10)


async def test_stop_then_retry_with_rescue_model(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_rescue] fix the calculator")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=120)
    task = await _task(sid)
    assert task.status == "failed"
    escs = await _db_rows(Escalation, Escalation.task_id == task.id, order=Escalation.created_at)
    assert [e.trigger for e in escs] == ["E2", "STOP"]
    events = await events_of(sid)
    req = next(e.payload for e in events if e.type == "approval.requested")
    assert req["kind"] == "task_failed" and req["payload"]["task_id"] == task.id
    assert req["payload"]["rescue_model"] == "Demo frontier model"
    assert len(req["payload"]["tried"]) == 2

    r = await stack.http.post(f"/api/v1/approvals/{req['approval_id']}", json={"decision": "retry"})
    assert r.status_code == 200 and r.json()["status"] == "allowed"
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed"
    runs = await _db_rows(Run, Run.task_id == task.id, Run.kind == "executor", order=Run.started_at)
    assert [r.role for r in runs] == ["open_executor", "frontier_executor", "rescue"]
    assert runs[-1].handoff_in and runs[-1].handoff_in["trigger"] == "STOP"
    decisions = await _db_rows(
        RoutingDecision, RoutingDecision.task_id == task.id, order=RoutingDecision.created_at
    )
    assert [d.rule_id for d in decisions] == ["R9-default", "rescue"]
    assert "return a + b" in await _calc(stack, sid)


async def test_model_down_switches_then_escalates(stack: Stack) -> None:
    """The run's model stops answering (all endpoints fail): E7 switches model; with none left for the role, the task
    escalates with a handoff instead of failing (FR-R4)."""
    sid = await create_session(stack, "[fake:m7_model_down] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-frontier"
    runs = await _db_rows(Run, Run.task_id == task.id, Run.kind == "executor", order=Run.started_at)
    assert [(r.role, r.model_id) for r in runs] == [
        ("open_executor", "fake-open"),
        ("frontier_executor", "fake-frontier"),
    ]
    assert runs[1].handoff_in and runs[1].handoff_in["trigger"] == "E7"
    escs = await _db_rows(Escalation, Escalation.task_id == task.id)
    assert [(e.trigger, e.from_model, e.to_model) for e in escs] == [("E7", "fake-open", "fake-frontier")]
    assert "return a + b" in await _calc(stack, sid)


# ---------------------------------------------------------------- ADR 0012: progress-based escalation
async def _assessments(sid: str) -> list[dict[str, Any]]:
    return [e.payload for e in await events_of(sid) if e.type == "task.assessment"]


async def test_changing_errors_without_progress_escalate_early(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_churn] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-frontier"
    found = await _assessments(sid)
    assert [(a["progress"], a["action"], a["trigger"]) for a in found] == [
        ("first", "reflect", "E1"),
        ("stalled", "escalate", "E2"),
    ], found
    assert all(a["judge"] is None for a in found)
    escs = await _db_rows(Escalation, Escalation.task_id == task.id)
    assert [(e.trigger, e.from_model, e.to_model) for e in escs] == [("E2", "fake-open", "fake-frontier")]
    runs = await _db_rows(Run, Run.task_id == task.id, Run.kind == "executor", order=Run.started_at)
    history = runs[1].handoff_in["attempt_history"]
    assert len(history) == 2 and all("test" in line for line in history), history
    assert "return a + b\n" in await _calc(stack, sid)


async def test_missing_dependency_gets_one_guided_retry(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_envfix] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-open" and task.attempts == 2
    found = await _assessments(sid)
    assert [(a["action"], a["trigger"]) for a in found] == [("reflect", "ENV")], found
    assert "missing_pkg_xyz" in found[0]["environment"]
    assert await _db_rows(Escalation, Escalation.task_id == task.id) == []
    assert "missing_pkg_xyz" not in await _calc(stack, sid)


async def test_unclear_failure_asks_the_judge(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_judge] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-frontier"
    found = await _assessments(sid)
    assert [(a["progress"], a["action"]) for a in found] == [("first", "reflect"), ("changed", "escalate")], (
        found
    )
    assert found[1]["judge"]["action"] == "escalate" and found[1]["judge"]["confidence"] == 0.9
    escs = await _db_rows(Escalation, Escalation.task_id == task.id)
    assert [(e.from_model, e.to_model) for e in escs] == [("fake-open", "fake-frontier")]


# ---------------------------------------------------------------- ADR 0013: cheaper steps before a frontier run


async def test_escalation_asks_the_advisor_before_a_frontier_run(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_advise] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-open"
    runs = await _db_rows(
        Run, Run.task_id == task.id, Run.kind.in_(["executor", "advisor"]), order=Run.started_at
    )
    assert [(r.kind, r.role, r.model_id) for r in runs] == [
        ("executor", "open_executor", "fake-open"),
        ("advisor", "advisor", "fake-frontier"),
        ("executor", "open_executor", "fake-open"),
    ]
    assert runs[2].handoff_in and runs[2].handoff_in["trigger"] == "E2"
    escs = await _db_rows(Escalation, Escalation.task_id == task.id)
    assert [(e.trigger, e.from_model, e.to_model) for e in escs] == [("E2", "fake-open", "fake-open")]
    events = await events_of(sid)
    esc = next(e.payload for e in events if e.type == "escalation")
    assert esc["action"] == "advise" and "fix plan from the advisor" in esc["reason"]
    assert "return a + b" in await _calc(stack, sid)


async def test_a_loop_gets_one_fresh_restart(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:m7_restart] fix the calculator")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    task = await _task(sid)
    assert task.status == "passed" and task.model_id == "fake-open"
    runs = await _db_rows(
        Run, Run.task_id == task.id, Run.kind.in_(["executor", "advisor"]), order=Run.started_at
    )
    assert [(r.kind, r.role) for r in runs] == [("executor", "open_executor"), ("executor", "open_executor")]
    assert runs[0].outcome == "loop" and runs[1].handoff_in and runs[1].handoff_in["trigger"] == "E4"
    escs = await _db_rows(Escalation, Escalation.task_id == task.id)
    assert [(e.trigger, e.from_model, e.to_model) for e in escs] == [("E4", "fake-open", "fake-open")]
    esc = next(e.payload for e in await events_of(sid) if e.type == "escalation")
    assert esc["action"] == "restart"
    assert "return a + b" in await _calc(stack, sid)


async def test_a_long_retry_starts_a_fresh_conversation(stack: Stack) -> None:
    base = (await stack.http.get("/api/v1/routing")).json()
    body = {
        k: base[k] for k in ("profile", "bindings", "defaults", "confidential_mode", "allow_trial_endpoints")
    }
    body["defaults"]["fresh_retry_tokens"] = 1  # every retry starts fresh
    r = await stack.http.put("/api/v1/routing", json=body)
    assert r.status_code == 200, r.text
    try:
        sid = await create_session(stack, "[fake:m7_fresh] fix the calculator")
        await wait_db(lambda: _session_status(sid, "idle"), timeout=90)
    finally:
        assert (await stack.http.delete("/api/v1/routing")).status_code == 200
    task = await _task(sid)
    # The @fresh steps run only after a fresh retry: one run, two checks, no escalation.
    assert task.status == "passed" and task.model_id == "fake-open" and task.attempts == 2
    runs = await _db_rows(Run, Run.task_id == task.id, Run.kind == "executor")
    assert len(runs) == 1
    assert await _db_rows(Escalation, Escalation.task_id == task.id) == []
    assert "return a + b\n" in await _calc(stack, sid)
