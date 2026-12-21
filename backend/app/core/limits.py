"""Limits for accounts that signed up (ADR 0047). The admin has none."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import get_settings
from app.db.models import Job, Project, User
from app.db.models import Session as SessionRow


async def _visitor(db: AsyncSession, user_id: str) -> bool:
    """True for an account with limits. Locks its row until the commit, so two requests at once cannot both pass."""
    is_admin = (
        await db.execute(select(User.is_admin).where(User.id == user_id).with_for_update(key_share=True))
    ).scalar_one_or_none()
    return is_admin is False


async def check_projects(db: AsyncSession, user_id: str) -> None:
    """Before a project is made: each one is a volume on the worker's disk."""
    if not await _visitor(db, user_id):
        return
    limit = get_settings().USER_MAX_PROJECTS
    kind = Project.settings["kind"].astext  # the "no project" workspace does not count
    count = (
        await db.execute(
            select(func.count())
            .select_from(Project)
            .where(Project.owner_id == user_id, or_(kind.is_(None), kind != "chat"))
        )
    ).scalar_one()
    if count >= limit:
        raise AppError(
            409, "project_limit", f"You can have {limit} projects. Delete one on the Projects page first."
        )


async def check_turns(db: AsyncSession, user_id: str) -> None:
    """Before the agent starts work: one visitor must not take every worker slot, or the day's free model calls."""
    if not await _visitor(db, user_id):
        return
    settings = get_settings()
    turns = (
        select(func.count())
        .select_from(Job)
        .join(SessionRow, SessionRow.id == Job.session_id)
        .join(Project, Project.id == SessionRow.project_id)
        .where(Project.owner_id == user_id, Job.kind == "run_session_turn")
    )
    per_day = settings.USER_MAX_TURNS_PER_DAY
    if per_day:
        today = (
            await db.execute(turns.where(Job.created_at > datetime.now(UTC) - timedelta(days=1)))
        ).scalar_one()
        if today >= per_day:
            raise AppError(
                429,
                "daily_limit",
                f"You can send the agent {per_day} messages a day here. Try again tomorrow.",
            )
    limit = settings.USER_MAX_ACTIVE_TURNS
    active = (await db.execute(turns.where(Job.status.in_(("queued", "running"))))).scalar_one()
    if active >= limit:
        raise AppError(
            409,
            "turn_limit",
            "The agent is already working in another of your sessions. Wait for it, or stop it there.",
        )
