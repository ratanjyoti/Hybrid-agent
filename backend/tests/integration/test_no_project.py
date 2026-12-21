"""ADR 0038: a session with no project. A request to build something new gets a new, empty project of its own; a
question is answered where it is; ask mode only answers.

Run in the worker service: `docker compose run --rm worker pytest tests/integration/test_no_project.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import select

from app.db.models import Project, Run
from app.db.models import Session as SessionRow
from app.db.session import get_sessionmaker
from app.sandbox.manager import session_container_name, volume_name
from tests.integration.test_session_flow import Stack, _session_status, events_of, wait_db

pytestmark = [pytest.mark.integration, pytest.mark.docker]


@pytest.fixture
async def chat(stack: Stack) -> AsyncIterator[str]:
    """The "no project" workspace, ready; afterwards the projects these tests made are removed with their volumes."""
    r = await stack.http.post("/api/v1/projects/chat")
    assert r.status_code == 200, r.text
    pid = str(r.json()["id"])

    async def ready() -> bool:
        return (await stack.http.get(f"/api/v1/projects/{pid}")).json()["status"] == "ready"

    await wait_db(ready, timeout=120)
    try:
        yield pid
    finally:
        async with get_sessionmaker()() as db:
            sessions = list((await db.execute(select(SessionRow.id))).scalars())
            projects = list((await db.execute(select(Project.id))).scalars())
        for sid in sessions:
            await stack.manager.remove_container(session_container_name(sid))
        for p in projects:
            if p != stack.project_id:
                with contextlib.suppress(Exception):
                    await stack.manager.remove_volume(volume_name(p))


async def start(stack: Stack, project_id: str, text: str, mode: str) -> str:
    r = await stack.http.post(f"/api/v1/projects/{project_id}/sessions", json={"text": text, "mode": mode})
    assert r.status_code == 201, r.text
    return str(r.json()["session"]["id"])


async def session_row(sid: str) -> SessionRow:
    async with get_sessionmaker()() as db:
        row = await db.get(SessionRow, sid)
        assert row is not None
        return row


async def mounted_volumes(stack: Stack, sid: str) -> list[str]:
    def _mounts() -> list[str]:
        c = stack.manager.client.containers.get(session_container_name(sid))
        return [str(m.get("Name")) for m in c.attrs.get("Mounts", []) if m.get("Type") == "volume"]

    return await asyncio.to_thread(_mounts)


async def intake_runs(sid: str) -> int:
    async with get_sessionmaker()() as db:
        return len(
            list((await db.execute(select(Run).where(Run.session_id == sid, Run.kind == "intake"))).scalars())
        )


def payloads(events: list[Any], type_: str) -> list[dict[str, Any]]:
    return [e.payload for e in events if e.type == type_]


async def test_a_build_request_with_no_project_starts_a_new_project(stack: Stack, chat: str) -> None:
    sid = await start(stack, chat, "[fake:fresh_ludo] create a ludo game", "build")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=120)

    row = await session_row(sid)
    assert row.project_id != chat and row.title == "Ludo Game"
    async with get_sessionmaker()() as db:
        project = await db.get(Project, row.project_id)
        assert project is not None
        assert project.name == "Ludo Game" and project.status == "ready" and project.source_type == "empty"
        assert (project.settings or {}).get("kind") is None and project.settings["template"] == "blank"
    events = await events_of(sid)
    moved = payloads(events, "session.project")
    assert (
        len(moved) == 1 and moved[0]["project_id"] == row.project_id and moved[0]["from_project_id"] == chat
    )
    assert moved[0]["project_name"] == "Ludo Game"
    # The plan is made in the new project: its sandbox mounts the new project's volume, not the chat one.
    assert payloads(events, "plan.proposed") and not payloads(events, "error")
    assert await mounted_volumes(stack, sid) == [volume_name(row.project_id)]
    assert await intake_runs(sid) == 1  # one triage: the build reuses it

    listed = [p["name"] for p in (await stack.http.get("/api/v1/projects")).json()["items"]]
    assert "Ludo Game" in listed and "No project" not in listed
    chat_sessions = (await stack.http.get(f"/api/v1/projects/{chat}/sessions")).json()["items"]
    assert sid not in [s["id"] for s in chat_sessions]
    transcript = (await stack.http.get(f"/api/v1/sessions/{sid}/transcript")).json()
    assert any(i["kind"] == "project" and i["project_name"] == "Ludo Game" for i in transcript["items"])


async def test_a_question_with_no_project_is_answered_where_it_is(stack: Stack, chat: str) -> None:
    sid = await start(stack, chat, "[fake:fresh_question] what are the rules of ludo?", "build")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    row = await session_row(sid)
    assert row.project_id == chat
    events = await events_of(sid)
    assert [p["text"] for p in payloads(events, "message.completed")] == [
        "Ludo is a race game for two to four players."
    ]
    assert not payloads(events, "session.project") and not payloads(events, "error")
    listed = (await stack.http.get("/api/v1/projects")).json()["items"]
    assert [p["id"] for p in listed] == [stack.project_id]  # no project was made


async def test_ask_mode_with_no_project_only_answers(stack: Stack, chat: str) -> None:
    sid = await start(stack, chat, "[fake:fresh_ludo] create a ludo game", "ask")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    assert (await session_row(sid)).project_id == chat
    events = await events_of(sid)
    assert [p["text"] for p in payloads(events, "message.completed")] == [
        "Ludo is a race game for two to four players."
    ]
    assert not payloads(events, "session.project")
    assert await intake_runs(sid) == 0  # ask mode never runs the triage


async def test_a_follow_up_build_request_moves_a_chat_into_a_new_project(stack: Stack, chat: str) -> None:
    sid = await start(stack, chat, "[fake:fresh_question] what are the rules of ludo?", "build")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=120)
    assert await mounted_volumes(stack, sid) == [volume_name(chat)]  # the chat turn made a sandbox there

    r = await stack.http.post(
        f"/api/v1/sessions/{sid}/messages", json={"text": "[fake:fresh_ludo] now build it", "mode": "build"}
    )
    assert r.status_code in {200, 201, 202}, r.text
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=120)
    row = await session_row(sid)
    assert row.project_id != chat
    assert row.title == "About Ludo"  # the session keeps its title; the project is named from the follow-up
    async with get_sessionmaker()() as db:
        project = await db.get(Project, row.project_id)
        assert project is not None and project.name == "Ludo Game"
    # The old sandbox on the chat volume was replaced by one on the new project's volume.
    assert await mounted_volumes(stack, sid) == [volume_name(row.project_id)]
    assert row.worktree_path and row.base_commit
    events = await events_of(sid)
    assert len(payloads(events, "session.project")) == 1 and payloads(events, "plan.proposed")


async def test_a_new_projects_plan_has_no_public_api_risk(stack: Stack, chat: str) -> None:
    """ADR 0045: nothing in a new project is published, so its plan drops public_api and keeps the other tags. A
    revised plan drops it too, although the intake does not label the revise message new_project."""
    sid = await start(stack, chat, "[fake:m45_new_project] code a scheduler", "build")
    await wait_db(lambda: _session_status(sid, "waiting_approval"), timeout=120)
    plan = (await stack.http.get(f"/api/v1/sessions/{sid}/plan")).json()
    assert [t["risk_tags"] for t in plan["tasks"]] == [["security"]]

    feedback = "[fake:m45_new_project_revise] keep it small"
    r = await stack.http.post(f"/api/v1/plans/{plan['id']}/reject", json={"feedback": feedback})
    assert r.status_code == 200, r.text

    async def revised() -> bool:
        p = (await stack.http.get(f"/api/v1/sessions/{sid}/plan")).json()
        return bool(p) and p["id"] != plan["id"] and p["status"] == "draft"

    await wait_db(revised, timeout=120)
    again = (await stack.http.get(f"/api/v1/sessions/{sid}/plan")).json()
    assert [t["risk_tags"] for t in again["tasks"]] == [["security"]]
    events = await events_of(sid)
    assert len(payloads(events, "plan.proposed")) == 2 and not payloads(events, "error")
