"""Session workspace endpoints for the right panel (plan 4.5, 7.4): changes, files, terminal, undo, merge.

The API has no Docker socket: these call the worker over `app.rpc` (ADR 0005). Terminal commands are jobs that stream
their output as events.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app import rpc
from app.api.deps import DB, CurrentUser
from app.api.sessions import get_owned_session
from app.core.errors import bad_request, conflict
from app.core.ids import new_id
from app.core.redis import get_redis
from app.db.models import Job
from app.jobs.queue import enqueue
from app.rpc import RpcError
from app.sandbox.session_ops import TERMINAL_STOP_CHANNEL, terminal_check

router = APIRouter(tags=["workspace"])

MERGE_TIMEOUT_S = 120.0


def _rel(path: str) -> str:
    p = path.strip().replace("\\", "/")
    if p in {"", "."}:
        return "."
    parts = p.lstrip("/").split("/")
    if p.startswith("/") or ".." in parts or parts[0] == ".git" or len(p) > 1000:
        raise bad_request("path_outside", "The path must stay inside the project")
    return p


PathQuery = Annotated[str, Query(min_length=1, max_length=1000)]


class FileChangeOut(BaseModel):
    path: str
    status: Literal["added", "modified", "deleted"]
    additions: int
    deletions: int


class ChangesOut(BaseModel):
    base_commit: str
    head: str
    files: list[FileChangeOut]


class FileVersionsOut(BaseModel):
    path: str
    original: str | None
    modified: str | None
    too_large: bool
    language: str


class PathIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    force: bool = False

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if _rel(v) == ".":
            raise ValueError("a file path is required")
        return _rel(v)


class TreeEntry(BaseModel):
    path: str
    name: str
    type: Literal["file", "dir"]
    size: int | None = None
    secret: bool = False


class TreeOut(BaseModel):
    path: str
    children: list[TreeEntry]
    truncated: bool


class FilesOut(BaseModel):
    files: list[str]
    truncated: bool


class FileOut(BaseModel):
    path: str
    content: str | None
    sha256: str | None
    size: int | None
    too_large: bool
    binary: bool
    language: str


class FileSaveIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    content: str = Field(max_length=1_000_000)
    base_hash: str | None = Field(default=None, max_length=64)
    force: bool = False

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        return _rel(v)


class FileSavedOut(BaseModel):
    path: str
    sha256: str
    created: bool


class UndoOut(BaseModel):
    reset_to: str
    task_id: str | None


class MergeOut(BaseModel):
    commit: str
    branch: str


class RevertOut(BaseModel):
    path: str
    reverted: bool


class TerminalIn(BaseModel):
    command: str = Field(min_length=1, max_length=4000)


class TerminalOut(BaseModel):
    call_id: str
    job_id: str


class TerminalStopOut(BaseModel):
    stopping: bool


async def _call(op: str, args: dict[str, Any], timeout_s: float = rpc.DEFAULT_TIMEOUT_S) -> Any:
    return await rpc.call(get_redis(), op, args, timeout_s=timeout_s)


@router.get("/sessions/{session_id}/changes", response_model=ChangesOut)
async def changes(session_id: str, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("changes", {"session_id": s.id})


@router.get("/sessions/{session_id}/changes/file", response_model=FileVersionsOut)
async def change_file(session_id: str, path: PathQuery, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("change_file", {"session_id": s.id, "path": _rel(path)})


@router.post("/sessions/{session_id}/changes/revert", response_model=RevertOut)
async def revert(session_id: str, body: PathIn, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("revert", {"session_id": s.id, "path": body.path, "force": body.force})


@router.post("/sessions/{session_id}/undo", response_model=UndoOut)
async def undo(session_id: str, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("undo", {"session_id": s.id})


@router.post("/sessions/{session_id}/merge", response_model=MergeOut)
async def merge(session_id: str, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("merge", {"session_id": s.id}, timeout_s=MERGE_TIMEOUT_S)


@router.get("/sessions/{session_id}/tree", response_model=TreeOut)
async def tree(
    session_id: str, db: DB, user: CurrentUser, path: Annotated[str, Query(max_length=1000)] = "."
) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("tree", {"session_id": s.id, "path": _rel(path)})


@router.get("/sessions/{session_id}/files", response_model=FilesOut)
async def list_files(session_id: str, db: DB, user: CurrentUser) -> Any:
    """Every file of the worktree (git-tracked and untracked, not ignored), for the @ picker."""
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("files", {"session_id": s.id})


@router.get("/sessions/{session_id}/file", response_model=FileOut)
async def read_file(session_id: str, path: PathQuery, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    return await _call("file_read", {"session_id": s.id, "path": _rel(path)})


@router.put("/sessions/{session_id}/file", response_model=FileSavedOut)
async def save_file(session_id: str, body: FileSaveIn, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    await db.close()
    if body.path == ".":
        raise bad_request("path_required", "A file path is required")
    return await _call(
        "file_write",
        {
            "session_id": s.id,
            "path": body.path,
            "content": body.content,
            "base_hash": body.base_hash,
            "force": body.force,
        },
    )


@router.post("/sessions/{session_id}/terminal", response_model=TerminalOut, status_code=202)
async def terminal(session_id: str, body: TerminalIn, db: DB, user: CurrentUser) -> TerminalOut:
    """Run a command in the sandbox; output streams as tool events with `source: user` (Terminal tab)."""
    s = await get_owned_session(db, user.id, session_id)
    try:
        terminal_check(body.command, s.id)
    except RpcError as exc:
        raise bad_request(exc.code, exc.message) from exc
    busy = (
        await db.execute(
            select(Job.id).where(
                Job.session_id == s.id, Job.kind == "terminal_command", Job.status.in_(("queued", "running"))
            )
        )
    ).first()
    if busy is not None:
        raise conflict("terminal_busy", "A command is still running in the terminal")
    call_id = f"term_{new_id().lower()}"
    job_id = await enqueue(
        db,
        "terminal_command",
        {"session_id": s.id, "call_id": call_id, "command": body.command},
        session_id=s.id,
    )
    return TerminalOut(call_id=call_id, job_id=job_id)


@router.post("/sessions/{session_id}/terminal/stop", response_model=TerminalStopOut)
async def terminal_stop(session_id: str, db: DB, user: CurrentUser) -> TerminalStopOut:
    s = await get_owned_session(db, user.id, session_id)
    receivers = await get_redis().publish(TERMINAL_STOP_CHANNEL.format(session_id=s.id), "stop")
    return TerminalStopOut(stopping=bool(receivers))
