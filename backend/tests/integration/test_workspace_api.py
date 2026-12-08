"""M6 backend: the right-panel endpoints (changes, files, terminal, revert, undo, merge) through the worker RPC.

Uses the `stack` fixture of test_session_flow (real server, in-process worker loop and RPC server, real sandbox).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from sqlalchemy import select

from app import rpc
from app.core.redis import get_redis
from app.db.models import Task
from app.db.session import get_sessionmaker
from app.sandbox.manager import worktree_path
from tests.integration.test_session_flow import Stack, _session_status, create_session, events_of, wait_db

pytestmark = [pytest.mark.integration, pytest.mark.docker]


async def built_session(stack: Stack) -> str:
    sid = await create_session(stack, "[fake:turn_build] add(2, 3) returns -1, fix it")
    await wait_db(lambda: _session_status(sid, "idle"), timeout=60)
    return sid


async def terminal_done(sid: str, call_id: str) -> dict[str, Any] | None:
    for e in await events_of(sid):
        if e.type == "tool.completed" and e.payload["call_id"] == call_id:
            return dict(e.payload)
    return None


async def terminal_output(sid: str, call_id: str) -> str:
    return "".join(
        e.payload["chunk"]
        for e in await events_of(sid)
        if e.type == "tool.output" and e.payload["call_id"] == call_id
    )


async def test_changes_files_revert_undo(stack: Stack) -> None:
    http = stack.http
    sid = await built_session(stack)
    async with get_sessionmaker()() as db:
        task = (await db.execute(select(Task).where(Task.session_id == sid))).scalar_one()
        assert task.checkpoint_commit  # finished tasks are committed (undo target)

    ch = (await http.get(f"/api/v1/sessions/{sid}/changes")).json()
    assert ch["files"] == [{"path": "calc.py", "status": "modified", "additions": 1, "deletions": 1}]
    assert ch["head"] == task.checkpoint_commit
    diff = (await http.get(f"/api/v1/sessions/{sid}/changes/file", params={"path": "calc.py"})).json()
    assert (
        "return a - b" in diff["original"]
        and "return a + b" in diff["modified"]
        and diff["language"] == "python"
    )

    tree = (await http.get(f"/api/v1/sessions/{sid}/tree")).json()
    names = {c["name"]: c["type"] for c in tree["children"]}
    assert names["calc.py"] == "file" and names["tests"] == "dir" and ".git" not in names
    sub = (await http.get(f"/api/v1/sessions/{sid}/tree", params={"path": "tests"})).json()
    assert {c["path"] for c in sub["children"]} == {"tests/__init__.py", "tests/test_calc.py"}
    listed = (await http.get(f"/api/v1/sessions/{sid}/files")).json()
    assert {"calc.py", "tests/test_calc.py"} <= set(listed["files"]) and listed["truncated"] is False

    f = (await http.get(f"/api/v1/sessions/{sid}/file", params={"path": "calc.py"})).json()
    assert "return a + b" in f["content"] and f["sha256"] and f["language"] == "python"
    r = await http.put(
        f"/api/v1/sessions/{sid}/file", json={"path": "calc.py", "content": "x = 1\n", "base_hash": "0" * 64}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_file"
    new = f["content"] + "\n\ndef sub(a, b):\n    return a - b\n"
    r = await http.put(
        f"/api/v1/sessions/{sid}/file", json={"path": "calc.py", "content": new, "base_hash": f["sha256"]}
    )
    assert r.status_code == 200 and r.json()["sha256"] != f["sha256"]
    r = await http.put(f"/api/v1/sessions/{sid}/file", json={"path": "notes/new.md", "content": "# hi\n"})
    assert r.status_code == 200 and r.json()["created"] is True
    ch = (await http.get(f"/api/v1/sessions/{sid}/changes")).json()
    assert {x["path"]: x["status"] for x in ch["files"]} == {"calc.py": "modified", "notes/new.md": "added"}

    for bad in ("../etc/passwd", ".git/config", "/etc/passwd"):
        r = await http.get(f"/api/v1/sessions/{sid}/file", params={"path": bad})
        assert r.status_code == 400, bad
    r = await http.get(f"/api/v1/sessions/{sid}/file", params={"path": "missing.py"})
    assert r.status_code == 404

    # Revert one file back to the session base.
    r = await http.post(f"/api/v1/sessions/{sid}/changes/revert", json={"path": "notes/new.md"})
    assert r.status_code == 200
    ch = (await http.get(f"/api/v1/sessions/{sid}/changes")).json()
    assert [x["path"] for x in ch["files"]] == ["calc.py"]

    # Undo 1: uncommitted edits are dropped (back to the task's checkpoint).
    r = await http.post(f"/api/v1/sessions/{sid}/undo")
    assert r.status_code == 200 and r.json()["reset_to"] == task.checkpoint_commit
    f = (await http.get(f"/api/v1/sessions/{sid}/file", params={"path": "calc.py"})).json()
    assert "def sub" not in f["content"] and "return a + b" in f["content"]
    # Undo 2: the task itself is undone (back to the session base).
    r = await http.post(f"/api/v1/sessions/{sid}/undo")
    assert r.status_code == 200 and r.json()["task_id"] == task.id
    assert (await http.get(f"/api/v1/sessions/{sid}/changes")).json()["files"] == []
    tasks = (await http.get(f"/api/v1/sessions/{sid}/tasks")).json()
    assert tasks[0]["status"] == "undone"
    assert any(e.type == "task.status" and e.payload["status"] == "undone" for e in await events_of(sid))
    r = await http.post(f"/api/v1/sessions/{sid}/undo")
    assert r.status_code == 409 and r.json()["error"]["code"] == "nothing_to_undo"


async def test_terminal_and_merge(stack: Stack) -> None:
    http = stack.http
    sid = await built_session(stack)

    r = await http.post(
        f"/api/v1/sessions/{sid}/terminal", json={"command": "echo hi-from-user && git log --oneline | wc -l"}
    )
    assert r.status_code == 202
    call_id = r.json()["call_id"]
    await wait_db(lambda: terminal_done(sid, call_id), timeout=30)
    done = await terminal_done(sid, call_id)
    assert done is not None and done["status"] == "ok" and done["exit_code"] == 0 and done["source"] == "user"
    assert "hi-from-user" in await terminal_output(sid, call_id)
    started = next(
        e for e in await events_of(sid) if e.type == "tool.started" and e.payload["call_id"] == call_id
    )
    assert started.payload["source"] == "user" and started.payload["run_id"] is None

    r = await http.post(f"/api/v1/sessions/{sid}/terminal", json={"command": "sudo ls"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "command_blocked"

    r = await http.post(f"/api/v1/sessions/{sid}/terminal", json={"command": "sleep 30; echo never"})
    slow = r.json()["call_id"]
    r2 = await http.post(f"/api/v1/sessions/{sid}/terminal", json={"command": "echo busy"})
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "terminal_busy"

    async def started_slow() -> bool:
        return any(e.type == "tool.started" and e.payload["call_id"] == slow for e in await events_of(sid))

    await wait_db(started_slow, timeout=30)
    await asyncio.sleep(0.5)
    r = await http.post(f"/api/v1/sessions/{sid}/terminal/stop")
    assert r.json()["stopping"] is True
    await wait_db(lambda: terminal_done(sid, slow), timeout=15)
    assert (await terminal_done(sid, slow))["status"] == "cancelled"  # type: ignore[index]

    # Transcript keeps user commands, marked as such.
    items = (await http.get(f"/api/v1/sessions/{sid}/transcript")).json()["items"]
    user_tools = [i for i in items if i["kind"] == "tool" and i.get("source") == "user"]
    assert {i["id"] for i in user_tools} == {call_id, slow}

    r = await http.post(f"/api/v1/sessions/{sid}/merge")
    assert r.status_code == 200, r.text
    assert r.json()["branch"] == "main"
    container = await stack.manager.ensure_session_container(stack.project_id, sid)
    main = await stack.manager.exec(container, ["cat", "/workspace/repo/calc.py"])
    assert "return a + b" in main.stdout
    head = await stack.manager.exec(container, ["git", "log", "-1", "--format=%s"], workdir="/workspace/repo")
    assert head.stdout.startswith("Merge agent/")
    wt = await stack.manager.exec(container, ["git", "status", "--porcelain"], workdir=worktree_path(sid))
    assert wt.stdout.strip() == ""


async def test_rpc_without_worker_is_503(db_clean: None) -> None:
    from app.core.errors import AppError

    with pytest.raises(AppError) as info:
        await rpc.call(get_redis(), "tree", {"session_id": "x"}, timeout_s=0.5)
    assert info.value.status == 503 and info.value.code == "worker_unavailable"


async def test_rpc_handler_errors(db_clean: None) -> None:
    redis = get_redis()

    async def boom(args: dict[str, Any]) -> Any:
        raise rpc.RpcError(409, "nope", "Not now", {"x": 1})

    async def crash(args: dict[str, Any]) -> Any:
        raise RuntimeError("secret detail")

    async def ok(args: dict[str, Any]) -> Any:
        return {"echo": args["v"]}

    ops = {"boom": boom, "crash": crash, "ok": ok}
    import time

    for op, expect in (
        ("ok", {"ok": True, "result": {"echo": 3}}),
        ("boom", None),
        ("crash", None),
        ("missing", None),
    ):
        body = json.dumps({"id": f"r-{op}", "op": op, "args": {"v": 3}, "deadline": time.time() + 5})
        await rpc._handle(redis, body, ops)
        reply = json.loads((await redis.blpop([rpc.reply_key(f"r-{op}")], timeout=1))[1])
        if expect:
            assert reply == expect
        elif op == "boom":
            assert reply == {
                "ok": False,
                "status": 409,
                "code": "nope",
                "message": "Not now",
                "details": {"x": 1},
            }
        elif op == "crash":
            assert reply["status"] == 500 and "secret detail" not in reply["message"]
        else:
            assert reply["code"] == "unknown_op"
    # Expired requests are skipped.
    await rpc._handle(redis, json.dumps({"id": "late", "op": "ok", "args": {"v": 1}, "deadline": 0}), ops)
    assert await redis.llen(rpc.reply_key("late")) == 0
