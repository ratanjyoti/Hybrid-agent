"""The Settings page (plan 7.4 "Settings", ADR 0044): the default for new sessions, plus a read-only view of the
sandbox limits, budgets and versions, which come from .env and the server."""

from __future__ import annotations

import platform
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DB, AdminUser, CurrentUser
from app.core.settings import get_settings
from app.db.models import Setting, User
from app.llm.budget import budget_statuses, month_start, user_month

router = APIRouter(prefix="/settings", tags=["settings"])

DEFAULTS_KEY = "session_defaults"  # row in the `settings` table


class SessionDefaults(BaseModel):
    """What a new session starts with. Default mode and policy stay in the browser (they pick the composer's values)."""

    auto_approve_plans: bool = False


class SessionDefaultsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_approve_plans: bool


class SandboxOut(BaseModel):
    image: str
    cpus: float
    memory: str  # Docker's notation, e.g. "4g"
    network: Literal["bridge", "none"]  # the default; a project can override it on its settings page
    idle_minutes: int


class BudgetsOut(BaseModel):
    task_usd: Decimal
    session_usd: Decimal
    month_usd: Decimal
    month_spent_usd: Decimal  # what the month budget check counts
    month_start: datetime


class AboutOut(BaseModel):
    version: str
    python: str
    schema_revision: str | None  # Alembic revision of the database; None when it cannot be read
    llm_mode: Literal["live", "fake"]


class AppSettingsOut(BaseModel):
    session_defaults: SessionDefaults
    sandbox: SandboxOut
    budgets: BudgetsOut
    about: AboutOut


async def load_session_defaults(db: AsyncSession) -> SessionDefaults:
    row = (await db.execute(select(Setting).where(Setting.key == DEFAULTS_KEY))).scalar_one_or_none()
    if row is None:
        return SessionDefaults()
    try:
        return SessionDefaults.model_validate(row.value)
    except ValidationError:
        return SessionDefaults()  # a value that no longer fits falls back to the built-in default


async def save_session_defaults(db: AsyncSession, d: SessionDefaults) -> None:
    value = d.model_dump(mode="json")
    stmt = insert(Setting).values(key=DEFAULTS_KEY, value=value)
    # Column.onupdate does not run on an upsert, so updated_at is set here.
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": value, "updated_at": func.now()}
        )
    )


async def _schema_revision(db: AsyncSession) -> str | None:
    try:
        return (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()
    except Exception:
        await db.rollback()
        return None


async def settings_out(db: AsyncSession, version: str, user: User) -> AppSettingsOut:
    s = get_settings()
    now = datetime.now(UTC)
    if user.is_admin:
        month = next(b for b in await budget_statuses(db, settings=s, now=now) if b.name == "month")
    else:  # their own limit and spending; the installation's is not theirs to see (ADR 0047)
        month = await user_month(db, user.id, s, now)
    return AppSettingsOut(
        session_defaults=await load_session_defaults(db),
        sandbox=SandboxOut(
            image=s.SANDBOX_IMAGE,
            cpus=s.SANDBOX_CPUS,
            memory=s.SANDBOX_MEMORY,
            network=s.SANDBOX_NETWORK,
            idle_minutes=s.SANDBOX_IDLE_MINUTES,
        ),
        budgets=BudgetsOut(
            task_usd=s.TASK_BUDGET_USD,
            session_usd=s.SESSION_BUDGET_USD,
            month_usd=month.limit_usd,
            month_spent_usd=month.spent_usd,
            month_start=month_start(now),
        ),
        about=AboutOut(
            version=version,
            python=platform.python_version(),
            schema_revision=await _schema_revision(db),
            llm_mode=s.LLM_MODE,
        ),
    )


@router.get("", response_model=AppSettingsOut)
async def get_app_settings(request: Request, db: DB, user: CurrentUser) -> AppSettingsOut:
    return await settings_out(db, request.app.version, user)


@router.put("/session-defaults", response_model=AppSettingsOut)
async def put_session_defaults(
    body: SessionDefaultsIn, request: Request, db: DB, user: AdminUser
) -> AppSettingsOut:
    """Applies to sessions made from now on; an existing session keeps its own value (PATCH /sessions/{id})."""
    await save_session_defaults(db, SessionDefaults(**body.model_dump()))
    await db.commit()
    return await settings_out(db, request.app.version, user)
