"""Worker-side operations on a session's sandbox for the right panel (plan 7.4: Changes, Files, Terminal).

The API reaches these through `app.rpc` (request/reply) and, for terminal commands, the job queue (`terminal_command`,
streamed as events). Every op opens the session's container (starting it if it was stopped for idleness) and makes
sure the worktree exists.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from docker.models.containers import Container
from sqlalchemy import select

from app.agent.tools.runtime import OutputStream
from app.core.ids import new_id
from app.core.logging import get_logger
from app.core.redis import get_redis, push_token_key
from app.core.settings import env_value
from app.db.models import Project, Task
from app.db.models import Session as SessionRow
from app.db.session import get_sessionmaker
from app.events.writer import EventWriter
from app.rpc import RpcError
from app.sandbox.manager import SandboxError, SandboxManager, get_manager
from app.sandbox.policy import classify
from app.sandbox.secret_files import is_secret
from app.sandbox.workspace import MergeConflict, Workspace

log = get_logger(__name__)

TERMINAL_TIMEOUT_S = 600
TERMINAL_STOP_CHANNEL = "terminal-stop:{session_id}"


@dataclass
class SessionSandbox:
    manager: SandboxManager
    workspace: Workspace
    container: Container
    root: str
    session_id: str
    project_id: str
    base_commit: str
    default_branch: str
    status: str
    allow_secrets: bool


async def open_sandbox(session_id: str, manager: SandboxManager | None = None) -> SessionSandbox:
    m = manager or get_manager()
    async with get_sessionmaker()() as db:
        session = await db.get(SessionRow, session_id)
        if session is None:
            raise RpcError(404, "not_found", "Session was not found")
        project = await db.get(Project, session.project_id)
        if project is None or project.status != "ready":
            raise RpcError(409, "project_not_ready", "The project is not ready")
        settings = project.settings or {}
        try:
            container = await m.ensure_session_container(
                project.id,
                session.id,
                network=settings.get("network"),
                cache_volume=settings.get("cache_volume"),
            )
        except SandboxError as exc:  # no room (ADR 0047)
            raise RpcError(409, exc.code, exc.message) from exc
        ws = Workspace(m, project.id)
        info = await ws.create_worktree(container, session.id)
        if not session.base_commit or not session.worktree_path:
            session.base_commit = session.base_commit or info.base_commit
            session.worktree_path, session.branch = info.path, info.branch
            session.sandbox_container = container.name
            await db.commit()
        return SessionSandbox(
            manager=m,
            workspace=ws,
            container=container,
            root=info.path,
            session_id=session.id,
            project_id=project.id,
            base_commit=session.base_commit or info.base_commit,
            default_branch=project.default_branch,
            status=session.status,
            allow_secrets=session.allow_secret_files,
        )


def _fileops_error(reply: dict[str, Any]) -> RpcError:
    code = str(reply.get("error") or "fileops_failed")
    status = {
        "not_found": 404,
        "stale": 409,
        "path_outside": 400,
        "is_directory": 400,
        "secret_file": 403,
        "protected_path": 403,
        "too_large": 413,
    }.get(code, 400)
    return RpcError(status, code, str(reply.get("message") or code))


def _guard_running(sb: SessionSandbox, force: bool, what: str) -> None:
    if sb.status in {"running", "waiting_approval"} and not force:
        raise RpcError(409, "agent_running", f"The agent is working in this session. {what} anyway?")


# ---------------------------------------------------------------------- ops
async def op_tree(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    reply = await sb.manager.fileops(
        sb.container, {"op": "children", "root": sb.root, "path": args.get("path") or "."}
    )
    if not reply.get("ok"):
        raise _fileops_error(reply)
    for child in reply["children"]:
        child["secret"] = child.get("type") == "file" and is_secret(child["path"])
    return {"path": reply["path"], "children": reply["children"], "truncated": reply.get("truncated", False)}


async def op_files(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    files, truncated = await sb.workspace.list_files(sb.container, sb.session_id)
    return {"files": files, "truncated": truncated}


async def op_file_read(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    path = str(args["path"])
    if is_secret(path) and not sb.allow_secrets:
        raise RpcError(403, "secret_file", "This looks like a secret file; it is not shown here")
    reply = await sb.manager.fileops(
        sb.container, {"op": "read_raw", "root": sb.root, "path": path, "allow_secrets": True}
    )
    if not reply.get("ok"):
        raise _fileops_error(reply)
    return {
        "path": reply["path"],
        "content": reply.get("content"),
        "sha256": reply.get("sha256"),
        "size": reply.get("size"),
        "too_large": bool(reply.get("too_large")),
        "binary": bool(reply.get("binary")),
        "language": _language(reply["path"]),
    }


async def op_file_write(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    _guard_running(sb, bool(args.get("force")), "Save")
    path = str(args["path"])
    if is_secret(path) and not sb.allow_secrets:
        raise RpcError(403, "secret_file", "This looks like a secret file; it cannot be edited here")
    reply = await sb.manager.fileops(
        sb.container,
        {
            "op": "write",
            "root": sb.root,
            "path": path,
            "content": args["content"],
            "expected_sha256": args.get("base_hash"),
            "allow_secrets": True,
        },
    )
    if not reply.get("ok"):
        err = _fileops_error(reply)
        if err.code == "stale":
            err.code, err.message = (
                "stale_file",
                "The file changed since you opened it. Reload it, then save again.",
            )
        raise err
    return {"path": reply["path"], "sha256": reply["sha256"], "created": reply.get("created", False)}


async def op_changes(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    files = await sb.workspace.changes(sb.container, sb.session_id, sb.base_commit)
    head = await sb.workspace.head(sb.container, sb.session_id)
    return {"base_commit": sb.base_commit, "head": head, "files": [f.to_dict() for f in files]}


async def op_change_file(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    path = str(args["path"])
    if is_secret(path) and not sb.allow_secrets:
        raise RpcError(403, "secret_file", "This looks like a secret file; it is not shown here")
    try:
        return await sb.workspace.file_versions(sb.container, sb.session_id, sb.base_commit, path)
    except SandboxError as exc:
        raise RpcError(400, exc.code, exc.message) from exc


async def op_revert(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    _guard_running(sb, bool(args.get("force")), "Revert")
    try:
        await sb.workspace.revert_file(sb.container, sb.session_id, sb.base_commit, str(args["path"]))
    except SandboxError as exc:
        raise RpcError(400, exc.code, exc.message) from exc
    return {"path": args["path"], "reverted": True}


async def op_undo(args: dict[str, Any]) -> dict[str, Any]:
    """Undo the last task: drop uncommitted changes, or reset to the checkpoint before the last one."""
    sb = await open_sandbox(str(args["session_id"]))
    _guard_running(sb, False, "Undo")
    dirty = await sb.manager.sh(sb.container, "git status --porcelain", workdir=sb.root, check=False)
    head = await sb.workspace.head(sb.container, sb.session_id)
    last = await sb.workspace.last_checkpoint(sb.container, sb.session_id)
    # Commits the agent made itself after the last checkpoint (in a task that did not pass) count as uncommitted
    # work: Undo goes back to that checkpoint, not to the one before it.
    moved = last is not None and last != head
    async with get_sessionmaker()() as db:
        tasks = list(
            (
                await db.execute(
                    select(Task)
                    .where(Task.session_id == sb.session_id, Task.status != "undone")
                    .order_by(Task.seq.desc())
                )
            ).scalars()
        )
        checkpointed = [t for t in tasks if t.checkpoint_commit]
        target: str | None
        if dirty.stdout.strip() or moved:
            target = last if moved else head
            undone = next((t for t in tasks if not t.checkpoint_commit), None)
        elif checkpointed:
            undone = checkpointed[0]
            target = checkpointed[1].checkpoint_commit if len(checkpointed) > 1 else sb.base_commit
        else:
            raise RpcError(409, "nothing_to_undo", "There is nothing to undo in this session")
        assert target is not None
        await sb.workspace.undo(sb.container, sb.session_id, target)
        if undone is not None:
            undone.status, undone.checkpoint_commit = "undone", None
            undone.ended_at = undone.ended_at or datetime.now(UTC)
        await db.commit()
    if undone is not None:
        await EventWriter(sb.session_id).emit(
            "task.status",
            {
                "task_id": undone.id,
                "seq": undone.seq,
                "title": undone.title,
                "status": "undone",
                "model_id": undone.model_id,
                "attempts": undone.attempts,
                "cost_usd": undone.cost_usd,
            },
        )
    return {"reset_to": target, "task_id": undone.id if undone else None}


async def op_merge(args: dict[str, Any]) -> dict[str, Any]:
    sb = await open_sandbox(str(args["session_id"]))
    _guard_running(sb, False, "Merge")
    await sb.workspace.checkpoint(sb.container, sb.session_id, "agent: changes before merge")
    try:
        commit = await sb.workspace.merge(sb.container, sb.session_id, sb.default_branch)
    except MergeConflict as exc:
        raise RpcError(409, "merge_conflict", exc.message, {"files": exc.files}) from exc
    except SandboxError as exc:
        raise RpcError(409, exc.code, exc.message) from exc
    return {"commit": commit, "branch": sb.default_branch}


async def op_push(args: dict[str, Any]) -> dict[str, Any]:
    """Commit the session's work and push its branch to a remote (ADR 0020). The API checked the URL and branch."""
    session_id = str(args["session_id"])
    token: str | None = None
    if args.get("has_token"):
        raw = await get_redis().getdel(push_token_key(session_id))
        token = (raw.decode() if isinstance(raw, bytes) else raw) or None
        if token is None:
            raise RpcError(400, "token_expired", "The token expired before the push started. Try again.")
    if token is None and args.get("server_token"):
        token = env_value(os.environ.get("GITHUB_TOKEN")).strip() or None
    sb = await open_sandbox(session_id)
    _guard_running(sb, False, "Push")
    await sb.workspace.checkpoint(sb.container, sb.session_id, str(args.get("message") or "agent: changes"))
    try:
        commit = await sb.workspace.push_branch(
            sb.container, sb.session_id, str(args["url"]), str(args["branch"]), token
        )
    except SandboxError as exc:
        raise RpcError(409, exc.code, exc.message) from exc
    log.info("workspace.pushed", session_id=session_id, branch=str(args["branch"]))
    return {"commit": commit, "branch": str(args["branch"])}


OPS = {
    "tree": op_tree,
    "files": op_files,
    "file_read": op_file_read,
    "file_write": op_file_write,
    "changes": op_changes,
    "change_file": op_change_file,
    "revert": op_revert,
    "undo": op_undo,
    "merge": op_merge,
    "push": op_push,
}


def _language(path: str) -> str:
    from app.sandbox.workspace import _language as lang

    return lang(path)


# ---------------------------------------------------------------------- terminal (job `terminal_command`)
def terminal_check(command: str, session_id: str) -> None:
    """The command policy for user commands: "deny" is refused; "ask" is allowed (the user is the one asking)."""
    from app.sandbox.manager import worktree_path

    decision = classify(command, worktree_path(session_id))
    if decision.action == "deny":
        raise RpcError(400, "command_blocked", f"This command is blocked: {decision.reason}")


async def run_terminal_command(session_id: str, call_id: str, command: str, redis: Any) -> dict[str, Any]:
    """Run a user command in the session sandbox; output streams as tool events with `source: user`."""
    events = EventWriter(session_id)
    await events.emit(
        "tool.started",
        {"run_id": None, "call_id": call_id, "tool": "bash", "args_summary": command[:200], "source": "user"},
    )
    started = time.monotonic()
    status, exit_code, summary = "error", None, ""
    try:
        sb = await open_sandbox(session_id)
        terminal_check(command, session_id)
        out = OutputStream(events, call_id)
        key = new_id().lower()
        task = asyncio.create_task(
            sb.manager.exec_stream(
                sb.container,
                command,
                workdir=sb.root,
                timeout_s=TERMINAL_TIMEOUT_S,
                on_output=out.add,
                exec_key=key,
            )
        )
        pubsub = redis.pubsub()
        await pubsub.subscribe(TERMINAL_STOP_CHANNEL.format(session_id=session_id))
        stopped = False
        try:
            while not task.done():
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                if msg is not None:
                    stopped = True
                    await sb.manager.kill(key)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(task), timeout=10)
                    break
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe()
                await pubsub.aclose()
            await out.close()
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            status, summary = "cancelled", "stopped"
        else:
            res = task.result()
            exit_code = res.exit_code
            if stopped or res.killed:
                status, summary = "cancelled", "stopped"
            elif res.timed_out:
                status, summary = "error", f"timed out after {TERMINAL_TIMEOUT_S} s"
            else:
                status = "ok" if res.exit_code == 0 else "error"
                summary = f"exit code: {res.exit_code}"
    except RpcError as exc:
        summary = exc.message
        await events.emit(
            "tool.output", {"call_id": call_id, "chunk": exc.message + "\n", "stream": "stderr"}
        )
    except SandboxError as exc:
        summary = exc.message
        await events.emit(
            "tool.output", {"call_id": call_id, "chunk": exc.message + "\n", "stream": "stderr"}
        )
    await events.emit(
        "tool.completed",
        {
            "call_id": call_id,
            "status": status,
            "exit_code": exit_code,
            "summary": summary,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "tool": "bash",
            "source": "user",
        },
    )
    return {"status": status, "exit_code": exit_code}
