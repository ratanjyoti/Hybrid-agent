"""Session workspace endpoints for the right panel (plan 4.5, 7.4): changes, files, terminal, undo, merge, push.

The API has no Docker socket: these call the worker over `app.rpc` (ADR 0005). Terminal commands are jobs that stream
their output as events.
"""

from __future__ import annotations

import posixpath
import re
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app import rpc
from app.api.deps import DB, CurrentUser
from app.api.projects import get_owned_project
from app.api.sessions import get_owned_session
from app.core.errors import bad_request, conflict
from app.core.ids import new_id
from app.core.redis import get_redis, push_token_key
from app.db.models import Job, Project
from app.jobs.queue import enqueue
from app.rpc import RpcError
from app.sandbox.session_ops import TERMINAL_STOP_CHANNEL, terminal_check
from app.sandbox.workspace import branch_name

router = APIRouter(tags=["workspace"])

MERGE_TIMEOUT_S = 120.0
PUSH_TIMEOUT_S = 360.0  # the worker gives git 300 s
PUSH_TOKEN_TTL_S = 120


def _rel(path: str) -> str:
    """A worktree-relative path, normalised. Refused: absolute paths, any '..', and anything in a .git directory.

    The path is normalised before the check, so './.git', './/.git' and 'sub/.git/config' are caught too
    (AUTH-SECURITY-02: only the first segment was checked). The sandbox's fileops.py refuses .git paths as well.
    """
    p = path.strip().replace("\\", "/")
    if len(p) > 1000 or "\x00" in p or p.startswith("/") or ".." in p.split("/"):
        raise bad_request("path_outside", "The path must stay inside the project")
    p = posixpath.normpath(p) if p else "."
    if p == ".":
        return "."
    if ".git" in p.split("/"):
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


class PushIn(BaseModel):
    """Push the session's branch (ADR 0020). Empty fields fall back to the project's repository and the session's
    branch name. The token is used once and never stored; without one the server's GITHUB_TOKEN is used, if set."""

    repo_url: str | None = Field(default=None, max_length=500)
    branch: str | None = Field(default=None, max_length=100)
    message: str | None = Field(default=None, max_length=300)
    token: str | None = Field(default=None, max_length=500)


class PushOut(BaseModel):
    repo_url: str
    branch: str
    commit: str
    branch_url: str | None  # GitHub only
    pull_request_url: str | None  # GitHub, when the branch shares history with the project's repository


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


BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")


def check_branch(name: str) -> str:
    """A branch name git accepts and a URL can carry: letters, digits, `.`, `_`, `-` and `/` between parts."""
    b = name.strip()
    if not BRANCH_RE.fullmatch(b) or ".." in b or "//" in b or b.endswith(("/", ".", ".lock")) or "/." in b:
        raise bad_request(
            "bad_branch", "Use a branch name of letters, digits, '-', '_', '.' and '/', e.g. agent/fix-login"
        )
    return b


def check_remote_url(url: str) -> str:
    """Only https remotes, and never with credentials in the URL (the token has its own field)."""
    u = url.strip()
    parts = urlsplit(u)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or any(ch.isspace() for ch in u)
        or parts.query
        or parts.fragment
    ):
        raise bad_request(
            "bad_repo_url", "Use the repository's https address, e.g. https://github.com/owner/repo.git"
        )
    if "@" in parts.netloc:
        raise bad_request("token_in_url", "Do not put a login or token in the URL. Use the token field.")
    return u


def _repo_key(url: str) -> str:
    parts = urlsplit(url.strip())
    return f"{(parts.hostname or '').lower()}/{parts.path.strip('/').removesuffix('.git').lower()}"


def github_links(url: str, branch: str, base: str | None) -> tuple[str | None, str | None]:
    """The branch page and, when `base` is given, the "open a pull request" page on GitHub."""
    parts = urlsplit(url)
    path = parts.path.strip("/").removesuffix(".git")
    if (parts.hostname or "").lower() not in {"github.com", "www.github.com"} or path.count("/") != 1:
        return None, None
    web = f"https://github.com/{path}"
    tree = f"{web}/tree/{quote(branch, safe='/')}"
    compare = f"{web}/compare/{quote(base, safe='/')}...{quote(branch, safe='/')}?expand=1" if base else None
    return tree, compare


@router.post("/sessions/{session_id}/push", response_model=PushOut)
async def push(session_id: str, body: PushIn, db: DB, user: CurrentUser) -> Any:
    s = await get_owned_session(db, user.id, session_id)
    project = await db.get(Project, s.project_id)
    if project is None:
        raise bad_request("no_project", "The session has no project")
    url = check_remote_url(body.repo_url or project.repo_url or "")
    branch = check_branch(body.branch or branch_name(s.id))
    same_repo = (
        project.source_type == "git"
        and bool(project.repo_url)
        and _repo_key(project.repo_url or "") == _repo_key(url)
    )
    base = project.default_branch if same_repo else None
    if not project.repo_url:
        project.repo_url = url  # remembered for the next push; never holds a token (check_remote_url)
        await db.commit()
    token = (body.token or "").strip()
    if not token and not user.is_admin:  # GITHUB_TOKEN writes to the admin's repositories (ADR 0047)
        raise bad_request("token_required", "Add a GitHub access token with write access to push")
    sid = s.id
    await db.close()
    if token:
        await get_redis().set(push_token_key(sid), token, ex=PUSH_TOKEN_TTL_S)
    res = await _call(
        "push",
        {
            "session_id": sid,
            "url": url,
            "branch": branch,
            "message": (body.message or "").strip(),
            "has_token": bool(token),
            "server_token": user.is_admin,
        },
        timeout_s=PUSH_TIMEOUT_S,
    )
    tree, compare = github_links(url, branch, base)
    return PushOut(
        repo_url=url, branch=branch, commit=res["commit"], branch_url=tree, pull_request_url=compare
    )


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


@router.get("/projects/{project_id}/files", response_model=FilesOut)
async def list_project_files(project_id: str, db: DB, user: CurrentUser) -> Any:
    """Every file at the project's default-branch HEAD, for the @ picker on Home, where there is no session yet.

    The worker answers with the same shape as the session list (op `project_files`: `git ls-tree` in the project's
    repository, no worktree needed)."""
    project = await get_owned_project(db, user.id, project_id)
    if project.status != "ready":
        raise conflict("project_not_ready", "The project is not ready yet (import still running or failed)")
    pid, branch = project.id, project.default_branch
    await db.close()
    return await _call("project_files", {"project_id": pid, "branch": branch})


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
