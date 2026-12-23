# ruff: noqa: F811 - pytest injects the imported `stack` fixture by parameter name
"""ADR 0053: the agent asks the user, through the real API, worker loop and sandbox (FakeModel answers).

- a vague request that is not small waits for an answer before any work; the next message is the answer
- Stop withdraws the question; a hands-off session never asks
- the coding model's ask_user waits for an answer through the approvals endpoint, once per task

Run in the worker service: `docker compose run --rm --no-deps worker pytest tests/integration/test_clarify_scenarios.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from app.agent.clarify import ASKED_ALREADY
from app.db.models import Approval, Job, Message, Run, Task
from app.db.session import get_sessionmaker
from tests.integration.test_session_flow import (  # noqa: F401 - `stack` is a fixture
    Stack,
    _session_status,
    create_session,
    events_of,
    stack,
    wait_db,
)

pytestmark = [pytest.mark.integration, pytest.mark.docker]

VAGUE = "[fake:clarify_first] make the calculator better"
ANSWER = "Fix add(): it should return the sum"


async def _rows(model: Any, *where: Any) -> list[Any]:
    async with get_sessionmaker()() as db:
        return list((await db.execute(select(model).where(*where))).scalars())


async def _approvals(sid: str) -> list[Approval]:
    return await _rows(Approval, Approval.session_id == sid)


async def _waiting(sid: str) -> bool:
    """The turn ended waiting for the user, and its job is closed (a new message is accepted)."""
    jobs = await _rows(Job, Job.session_id == sid, Job.status.in_(["queued", "running"]))
    return not jobs and await _session_status(sid, "waiting_approval")


async def _hands_off(stack: Stack) -> None:
    r = await stack.http.put("/api/v1/settings/session-defaults", json={"auto_approve_plans": True})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------- before the work
async def test_a_vague_request_waits_for_an_answer_then_runs_it(stack: Stack) -> None:
    sid = await create_session(stack, VAGUE)
    await wait_db(lambda: _waiting(sid), timeout=120)
    [ask] = await _approvals(sid)
    assert ask.kind == "clarify" and ask.status == "pending"
    assert ask.payload["questions"][0] == "Which part of the calculator: add() or mul()?"
    assert await _rows(Task, Task.session_id == sid) == []  # nothing spent beyond the intake
    kinds = {r.kind for r in await _rows(Run, Run.session_id == sid)}
    assert not kinds & {"executor", "planner"}
    detail = (await stack.http.get(f"/api/v1/sessions/{sid}")).json()
    assert detail["status_reason"] == "The agent has a question about your request"
    assert [a["id"] for a in detail["pending_approvals"]] == [ask.id]
    r = await stack.http.post(f"/api/v1/approvals/{ask.id}", json={"decision": "allow"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "answer_with_message"

    r = await stack.http.post(f"/api/v1/sessions/{sid}/messages", json={"text": ANSWER})
    assert r.status_code == 202, r.text
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    [ask] = await _approvals(sid)  # asked once: the answer is not questioned again
    assert ask.status == "allowed" and ask.payload["answer"] == ANSWER
    [message] = await _rows(Message, Message.id == ask.payload["answer_message_id"])
    assert message.content["clarifies"] == ask.id and message.content["text"] == ANSWER
    request = message.content["request"]
    assert request.startswith(VAGUE) and request.endswith(ANSWER) and "## The agent's questions" in request
    [task] = await _rows(Task, Task.session_id == sid)
    assert task.status == "passed" and ANSWER in task.description
    events = await events_of(sid)
    decided = [e.payload for e in events if e.type == "approval.decided"]
    assert decided[-1]["status"] == "allowed" and decided[-1]["payload"]["answer"] == ANSWER


async def test_stop_withdraws_the_question(stack: Stack) -> None:
    sid = await create_session(stack, VAGUE)
    await wait_db(lambda: _waiting(sid), timeout=120)
    r = await stack.http.post(f"/api/v1/sessions/{sid}/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    [ask] = await _approvals(sid)
    assert ask.status == "expired"
    transcript = (await stack.http.get(f"/api/v1/sessions/{sid}/transcript")).json()
    card = next(i for i in transcript["items"] if i["kind"] == "approval")
    assert card["approval_kind"] == "clarify" and card["status"] == "expired"


async def test_a_hands_off_session_never_asks(stack: Stack) -> None:
    await _hands_off(stack)
    sid = await create_session(stack, VAGUE)
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    assert await _approvals(sid) == []
    [task] = await _rows(Task, Task.session_id == sid)
    assert task.status == "passed"


# ---------------------------------------------------------------------- during the work
async def test_the_coding_model_asks_once_and_gets_the_answer(stack: Stack) -> None:
    sid = await create_session(stack, "[fake:ask_during] fix add()")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=120)
    [q] = await _approvals(sid)
    assert q.kind == "question" and q.payload["question"] == "Should add() also accept strings?"
    assert q.payload["task_id"]
    r = await stack.http.post(f"/api/v1/approvals/{q.id}", json={"decision": "allow"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "empty_answer"
    r = await stack.http.post(
        f"/api/v1/approvals/{q.id}", json={"decision": "allow", "answer": " Numbers only "}
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "allowed" and r.json()["payload"]["answer"] == "Numbers only"
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    assert len(await _approvals(sid)) == 1  # the second question got "decide yourself", no new approval
    events = await events_of(sid)
    asks = [e.payload for e in events if e.type == "tool.completed" and e.payload["tool"] == "ask_user"]
    assert [a["summary"] for a in asks] == ["The user answered: Numbers only", ASKED_ALREADY[:200]]
    [task] = await _rows(Task, Task.session_id == sid)
    assert task.status == "passed"
    statuses = [e.payload["status"] for e in events if e.type == "session.status"]
    assert statuses == ["running", "waiting_approval", "running", "idle"]


async def test_a_hands_off_run_has_no_ask_user(stack: Stack) -> None:
    await _hands_off(stack)
    sid = await create_session(stack, "[fake:ask_during] fix add()")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    assert await _approvals(sid) == []
    events = await events_of(sid)
    asks = [e.payload for e in events if e.type == "tool.completed" and e.payload["tool"] == "ask_user"]
    assert asks and all(a["status"] == "error" for a in asks)
    [task] = await _rows(Task, Task.session_id == sid)
    assert task.status == "passed"
