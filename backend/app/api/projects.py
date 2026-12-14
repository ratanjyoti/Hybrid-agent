"""Projects endpoints (FR-P1 - FR-P5)."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.api.deps import DB, CurrentUser, SettingsDep
from app.api.pagination import PageParams, decode_cursor, encode_cursor, parse_dt
from app.core.errors import AppError, bad_request, not_found
from app.core.ids import new_id
from app.core.redis import get_redis, import_token_key
from app.db.models import Project
from app.jobs.queue import enqueue

router = APIRouter(prefix="/projects", tags=["projects"])

TEMPLATES = ("blank", "nextjs", "fastapi", "pylib")


_GIT_URL = re.compile(r"^https://[A-Za-z0-9._~\-]+(:\d+)?/[A-Za-z0-9._~\-/]+?(\.git)?/?$")


class GitSource(BaseModel):
    type: Literal["git"]
    url: str = Field(max_length=500)
    token: str | None = Field(default=None, max_length=500)  # used once for the clone, never stored

    @field_validator("url")
    @classmethod
    def _https_only(cls, v: str) -> str:
        v = v.strip()
        if not _GIT_URL.match(v) or "@" in v:
            raise ValueError("Use an https git URL without credentials, e.g. https://github.com/org/repo.git")
        return v


class EmptySource(BaseModel):
    type: Literal["empty"]
    template: Literal["blank", "nextjs", "fastapi", "pylib"] = "blank"


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    source: GitSource | EmptySource = Field(discriminator="type")


class VerifyCommands(BaseModel):
    setup: list[str] = Field(default_factory=list, max_length=20)
    build: list[str] = Field(default_factory=list, max_length=20)
    lint: list[str] = Field(default_factory=list, max_length=20)
    typecheck: list[str] = Field(default_factory=list, max_length=20)
    test: list[str] = Field(default_factory=list, max_length=20)
    test_narrow: str | None = Field(default=None, max_length=500)


class ProjectSettings(BaseModel):
    verify: VerifyCommands | None = None
    verify_detected: VerifyCommands | None = None
    network: Literal["bridge", "none"] | None = None
    summary: str | None = None


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    default_branch: str | None = Field(
        default=None, min_length=1, max_length=200, pattern=r"^[A-Za-z0-9._/\-]+$"
    )
    verify: VerifyCommands | None = None
    network: Literal["bridge", "none"] | None = None


class ProjectOut(BaseModel):
    id: str
    name: str
    source_type: str
    repo_url: str | None
    default_branch: str
    status: str
    error: str | None
    settings: dict[str, Any]
    kind: str = "project"  # project | chat (the hidden "No project" workspace, ADR 0038)
    created_at: datetime
    updated_at: datetime


class ProjectPage(BaseModel):
    items: list[ProjectOut]
    next_cursor: str | None


def to_out(p: Project) -> ProjectOut:
    return ProjectOut(
        id=p.id,
        name=p.name,
        source_type=p.source_type,
        repo_url=p.repo_url,
        default_branch=p.default_branch,
        status=p.status,
        error=p.error,
        settings=p.settings or {},
        kind=str((p.settings or {}).get("kind") or "project"),
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


async def get_owned_project(db: DB, user_id: str, project_id: str) -> Project:
    project = await db.get(Project, project_id)
    if project is None or project.owner_id != user_id:
        raise not_found("Project")
    return project


@router.get("", response_model=ProjectPage)
async def list_projects(db: DB, user: CurrentUser, page: Annotated[PageParams, Depends()]) -> ProjectPage:
    stmt = select(Project).where(Project.owner_id == user.id, not_chat())
    if page.cursor:
        ts, pid = decode_cursor(page.cursor, 2)
        t = parse_dt(ts)
        stmt = stmt.where(or_(Project.updated_at < t, and_(Project.updated_at == t, Project.id < str(pid))))
    rows = (
        (await db.execute(stmt.order_by(Project.updated_at.desc(), Project.id.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    items = list(rows[: page.limit])
    nxt = encode_cursor([items[-1].updated_at, items[-1].id]) if len(rows) > page.limit else None
    return ProjectPage(items=[to_out(p) for p in items], next_cursor=nxt)


CHAT_NAME = "No project"  # ADR 0038; ADR 0008 called it "General chat"
OLD_CHAT_NAME = "General chat"


def not_chat() -> ColumnElement[bool]:
    """Projects lists leave out the hidden "no project" workspace (it has its own entry on Home) and evaluation
    projects (they belong to their run on the Evals page)."""
    kind = Project.settings["kind"].astext
    return or_(kind.is_(None), kind.not_in(("chat", "eval")))


def not_eval() -> ColumnElement[bool]:
    """Session lists leave out evaluation sessions; the Evals page links to them."""
    kind = Project.settings["kind"].astext
    return or_(kind.is_(None), kind != "eval")


async def _chat_project(db: DB, user_id: str) -> Project | None:
    """The user's "no project" workspace, if it exists. One made before ADR 0038 gets the new name."""
    project = (
        await db.execute(
            select(Project)
            .where(Project.owner_id == user_id, Project.settings["kind"].astext == "chat")
            .order_by(Project.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    if project is not None and project.name == OLD_CHAT_NAME:
        project.name = CHAT_NAME
        await db.commit()
        await db.refresh(project)
    return project


@router.get("/chat", response_model=ProjectOut)
async def get_chat_project(db: DB, user: CurrentUser) -> ProjectOut:
    """The "no project" workspace without creating it (the sidebar lists its sessions): 404 before first use."""
    project = await _chat_project(db, user.id)
    if project is None:
        raise not_found("Project")
    return to_out(project)


@router.post("/chat", response_model=ProjectOut)
async def ensure_chat_project(db: DB, user: CurrentUser) -> ProjectOut:
    """The user's "no project" workspace (ADR 0008, ADR 0038): an empty workspace for sessions that have no project
    of their own yet. Created on first use (a blank template import that takes a few seconds), then reused."""
    existing = await _chat_project(db, user.id)
    if existing is not None:
        if existing.status == "failed":
            return await retry_import(existing.id, db, user)
        return to_out(existing)
    body = ProjectCreate(name=CHAT_NAME, source=EmptySource(type="empty", template="blank"))
    out = await create_project(body, db, user)
    project = await db.get(Project, out.id)
    assert project is not None
    project.settings = {**(project.settings or {}), "kind": "chat"}
    await db.commit()
    await db.refresh(project)
    return to_out(project)


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, db: DB, user: CurrentUser) -> ProjectOut:
    pid = new_id()
    project = Project(
        id=pid,
        owner_id=user.id,
        name=body.name.strip(),
        source_type=body.source.type,
        repo_url=body.source.url if isinstance(body.source, GitSource) else None,
        volume_name=f"ca_ws_{pid.lower()}",
        status="importing",
        settings={"template": body.source.template} if isinstance(body.source, EmptySource) else {},
    )
    db.add(project)
    await db.flush()
    payload: dict[str, Any] = {"project_id": pid, "source": body.source.type}
    if isinstance(body.source, EmptySource):
        payload["template"] = body.source.template
    if isinstance(body.source, GitSource) and body.source.token:
        # Held only in memory: Redis runs without persistence; the worker deletes it when the import ends.
        await get_redis().set(import_token_key(pid), body.source.token, ex=600)
        payload["has_token"] = True
    await enqueue(db, "import_project", payload, idempotency_key=f"import:{pid}", commit=False)
    await db.commit()
    await db.refresh(project)
    return to_out(project)


@router.post("/upload", response_model=ProjectOut, status_code=201)
async def upload_project(
    db: DB,
    user: CurrentUser,
    settings: SettingsDep,
    name: Annotated[str, Form(min_length=1, max_length=200)],
    file: Annotated[UploadFile, File()],
) -> ProjectOut:
    if not (file.filename or "").lower().endswith(".zip"):
        raise bad_request("not_a_zip", "Upload a .zip file")
    pid = new_id()
    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = Path(settings.UPLOAD_DIR) / f"{pid}.zip"
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    size = 0
    with dest.open("wb") as fh:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                fh.close()
                dest.unlink(missing_ok=True)
                raise AppError(413, "too_large", f"The zip is larger than {settings.MAX_UPLOAD_MB} MB")
            fh.write(chunk)
    project = Project(
        id=pid,
        owner_id=user.id,
        name=name.strip(),
        source_type="zip",
        volume_name=f"ca_ws_{pid.lower()}",
        status="importing",
        settings={},
    )
    db.add(project)
    await db.flush()
    await enqueue(
        db,
        "import_project",
        {"project_id": pid, "source": "zip", "zip_path": str(dest)},
        idempotency_key=f"import:{pid}",
        commit=False,
    )
    await db.commit()
    await db.refresh(project)
    return to_out(project)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: str, db: DB, user: CurrentUser) -> ProjectOut:
    return to_out(await get_owned_project(db, user.id, project_id))


@router.patch("/{project_id}", response_model=ProjectOut)
async def patch_project(project_id: str, body: ProjectPatch, db: DB, user: CurrentUser) -> ProjectOut:
    project = await get_owned_project(db, user.id, project_id)
    if body.name is not None:
        project.name = body.name.strip()
    if body.default_branch is not None:
        project.default_branch = body.default_branch
    new_settings = dict(project.settings or {})
    if body.verify is not None:
        new_settings["verify"] = body.verify.model_dump()
    if body.network is not None:
        new_settings["network"] = body.network
    project.settings = new_settings
    await db.commit()
    await db.refresh(project)
    return to_out(project)


@router.post("/{project_id}/retry-import", response_model=ProjectOut)
async def retry_import(project_id: str, db: DB, user: CurrentUser) -> ProjectOut:
    project = await get_owned_project(db, user.id, project_id)
    if project.status != "failed":
        raise bad_request("not_failed", "Only a failed import can be retried")
    if project.source_type == "zip":
        raise bad_request("upload_again", "Upload the zip again to retry")
    project.status = "importing"
    project.error = None
    await enqueue(
        db, "import_project", {"project_id": project.id, "source": project.source_type}, commit=False
    )
    await db.commit()
    await db.refresh(project)
    return to_out(project)


@router.delete("/{project_id}", status_code=204)
async def delete_project(
    project_id: str, db: DB, user: CurrentUser, confirm: Annotated[str, Query(max_length=200)] = ""
) -> None:
    project = await get_owned_project(db, user.id, project_id)
    if confirm != project.name:
        raise bad_request("confirm_required", "Pass ?confirm=<project name> to delete this project")
    volume = project.volume_name
    await db.delete(project)
    await enqueue(db, "delete_project_volume", {"project_id": project_id, "volume": volume}, commit=False)
    await db.commit()
