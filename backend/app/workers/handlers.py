"""Job handlers by kind. Handlers are registered from their modules to keep imports light."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.core.logging import get_logger, redact_text
from app.core.redis import get_redis, import_token_key
from app.db.models import Project
from app.db.session import get_sessionmaker
from app.jobs.queue import ClaimedJob
from app.sandbox.manager import SandboxError, get_manager
from app.sandbox.workspace import ImportResult, Workspace
from app.workers.uploads import local_zip

log = get_logger(__name__)


class JobCancelled(Exception):
    """Raised by a handler when its work was cancelled by the user."""


Handler = Callable[[ClaimedJob], Awaitable[None]]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return register


async def _set_project(project_id: str, **fields: object) -> None:
    async with get_sessionmaker()() as db:
        project = await db.get(Project, project_id)
        if project is None:
            return
        for k, v in fields.items():
            setattr(project, k, v)
        await db.commit()


async def _remove_upload(zip_path: object) -> None:
    if zip_path:
        with contextlib.suppress(OSError):
            await asyncio.to_thread(Path(str(zip_path)).unlink, missing_ok=True)


@handler("import_project")
async def import_project(job: ClaimedJob) -> None:
    """Create the project volume and fill /workspace/repo from git, a zip or a template (plan section 6)."""
    pid = str(job.payload["project_id"])
    async with get_sessionmaker()() as db:
        project = await db.get(Project, pid)
        if project is None:
            log.info("import.project_gone", project_id=pid)
            return
        source = str(job.payload.get("source") or project.source_type)
        repo_url = project.repo_url
        template = str(job.payload.get("template") or (project.settings or {}).get("template") or "blank")
    token: str | None = None
    if job.payload.get("has_token"):
        # Read, not taken: a transient failure is retried by the queue, and the retry needs the token too (with
        # GETDEL it cloned without it and failed as "authentication required"). Deleted once the import ends;
        # the key's 10-minute expiry covers the rest.
        raw = await get_redis().get(import_token_key(pid))
        token = raw.decode() if isinstance(raw, bytes) else raw
    ws = Workspace(get_manager(), pid)
    zip_path = job.payload.get("zip_path")

    async def _done() -> None:
        await _remove_upload(zip_path)
        if token is not None:
            await get_redis().delete(import_token_key(pid))

    try:
        result: ImportResult
        if source == "git":
            if not repo_url:
                raise SandboxError("no_url", "The project has no repository URL")
            result = await ws.import_git(repo_url, token=token)
        elif source == "zip":
            zip_path = await local_zip(pid, str(zip_path) if zip_path else None)
            result = await ws.import_zip(zip_path)
        else:
            result = await ws.import_template(template)
    except SandboxError as exc:
        # Deterministic failure (bad URL, bad zip, auth): no retry, show the reason.
        message = redact_text(exc.message)
        if token:
            message = message.replace(token, "***")
        log.warning("import.failed", project_id=pid, code=exc.code)
        await _set_project(pid, status="failed", error=f"{exc.code}: {message}"[:2000])
        await _done()
        return
    except Exception as exc:
        # Transient (Docker or network trouble): the queue retries with backoff; keep the zip and the token for it.
        if job.attempts >= job.max_attempts:
            await _set_project(pid, status="failed", error=f"Import failed: {type(exc).__name__}")
            await _done()
        raise
    await _done()

    async with get_sessionmaker()() as db:
        project = await db.get(Project, pid)
        if project is None:  # deleted while importing
            await get_manager().remove_volume(ws.volume)
            return
        settings = dict(project.settings or {})
        settings["verify_detected"] = result.verify.to_dict()
        settings["languages"] = result.verify.languages
        settings["file_count"] = result.file_count
        settings["imported_head"] = result.head
        if source == "empty":
            settings["template"] = template
        project.settings = settings
        project.default_branch = result.default_branch
        project.status = "ready"
        project.error = None
        await db.commit()
    log.info("import.done", project_id=pid, source=source, files=result.file_count)


@handler("delete_project_volume")
async def delete_project_volume(job: ClaimedJob) -> None:
    volume = str(job.payload.get("volume") or "")
    if not volume.startswith("ca_ws_"):
        log.warning("project.volume_delete_refused", volume=volume)
        return
    manager = get_manager()
    if owner := job.payload.get("owner_id"):
        manager.set_owner(str(job.payload.get("project_id")), str(owner))
    removed = await manager.remove_volume(volume)
    log.info("project.volume_deleted", volume=volume, removed=removed)


@handler("run_session_turn")
async def session_turn(job: ClaimedJob) -> None:
    from app.agent import session_turn as turns

    result = await turns.run_session_turn(job.payload)
    if result.status == "stopped":
        raise JobCancelled


@handler("cleanup_session")
async def cleanup_session(job: ClaimedJob) -> None:
    """Remove a deleted session's sandbox container, worktree and branch."""
    from app.sandbox.manager import session_container_name

    session_id = str(job.payload["session_id"])
    project_id = str(job.payload["project_id"])
    manager = get_manager()
    await manager.remove_container(session_container_name(session_id))
    async with get_sessionmaker()() as db:
        project = await db.get(Project, project_id)
    if project is None or project.status != "ready":
        return
    await Workspace(manager, project_id).drop_session(session_id)
    log.info("session.cleaned", session_id=session_id)


@handler("terminal_command")
async def terminal_command(job: ClaimedJob) -> None:
    """A command the user typed in the Terminal tab (streamed as tool events with `source: user`)."""
    from app.sandbox.session_ops import run_terminal_command

    await run_terminal_command(
        str(job.payload["session_id"]), str(job.payload["call_id"]), str(job.payload["command"]), get_redis()
    )


@handler("run_eval")
async def run_eval(job: ClaimedJob) -> None:
    """An evaluation run started from the Evals page (plan section 15). Runs its sessions in-process."""
    from app.core import keystore
    from app.evals.runner import EvalRunner

    async with get_sessionmaker()() as db:
        await keystore.refresh(db, force=True)  # keys saved on the Settings page (ADR 0021)
    await EvalRunner(str(job.payload["eval_run_id"])).run()
