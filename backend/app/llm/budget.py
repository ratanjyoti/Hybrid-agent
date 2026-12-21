"""Budgets, checked before every model call (plan section 5.11): run, task, session and month."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import Settings, get_settings
from app.db.models import LlmCall, Project, Run, User
from app.db.models import Session as SessionRow


@dataclass(frozen=True)
class BudgetStatus:
    name: str  # run | task | session | user | month
    limit_usd: Decimal
    spent_usd: Decimal
    visitor: bool = False  # the session belongs to somebody who cannot raise the limits (ADR 0047)

    @property
    def reached(self) -> bool:
        return self.spent_usd >= self.limit_usd


class BudgetReached(Exception):
    def __init__(self, status: BudgetStatus) -> None:
        self.status = status
        reached = f"The {status.name} budget of ${status.limit_usd} is reached (spent ${status.spent_usd})."
        if status.name == "user":
            reached = f"Your monthly limit of ${status.limit_usd} is used up (spent ${status.spent_usd})."
        if status.visitor:
            renews = status.name in {"user", "month"}
            super().__init__(
                f"{reached} {'It starts again next month.' if renews else 'Start a new session.'}"
            )
            return
        hint = {
            "run": "the routing budget in backend/config/routing.yaml",
            "task": "TASK_BUDGET_USD in .env",
            "session": "SESSION_BUDGET_USD in .env",
            "month": "MONTHLY_BUDGET_USD in .env",
        }[status.name]
        super().__init__(f"{reached} To continue, raise {hint}.")


async def _sum(db: AsyncSession, *conds: object) -> Decimal:
    stmt = select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(*conds)  # type: ignore[arg-type]
    return Decimal((await db.execute(stmt)).scalar_one())


def month_start(now: datetime | None = None) -> datetime:
    t = now or datetime.now(UTC)
    return t.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def user_month(
    db: AsyncSession, user_id: str, settings: Settings, now: datetime | None = None
) -> BudgetStatus:
    """What an account that signed up has spent of its monthly limit (ADR 0047)."""
    spent = await _sum(db, LlmCall.user_id == user_id, LlmCall.created_at >= month_start(now))
    return BudgetStatus("user", settings.USER_MONTHLY_BUDGET_USD, spent, visitor=True)


async def budget_statuses(
    db: AsyncSession,
    *,
    run_id: str | None = None,
    run_max_usd: Decimal | None = None,
    task_id: str | None = None,
    session_id: str | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> list[BudgetStatus]:
    s = settings or get_settings()
    out: list[BudgetStatus] = []
    visitor: str | None = None  # the session's owner, unless that is the admin
    if session_id:
        visitor = (
            await db.execute(
                select(User.id)
                .join(Project, Project.owner_id == User.id)
                .join(SessionRow, SessionRow.project_id == Project.id)
                .where(SessionRow.id == session_id, User.is_admin.is_(False))
            )
        ).scalar_one_or_none()
    v = visitor is not None
    if run_id and run_max_usd is not None:
        out.append(BudgetStatus("run", run_max_usd, await _sum(db, LlmCall.run_id == run_id), v))
    if task_id:
        spent = await _sum(db, LlmCall.run_id.in_(select(Run.id).where(Run.task_id == task_id)))
        out.append(BudgetStatus("task", s.TASK_BUDGET_USD, spent, v))
    if session_id:
        spent = await _sum(db, LlmCall.session_id == session_id)
        out.append(BudgetStatus("session", s.SESSION_BUDGET_USD, spent, v))
    if visitor:
        out.append(await user_month(db, visitor, s, now))
    # llm_calls rows outlive their session and project (ADR 0042), so deleting them does not lower the month's spend.
    spent = await _sum(db, LlmCall.created_at >= month_start(now))
    out.append(BudgetStatus("month", s.MONTHLY_BUDGET_USD, spent, v))
    return out


async def check_budgets(db: AsyncSession, **kwargs: object) -> None:
    """Raise BudgetReached for the first budget that is used up (run, task, session, user, month)."""
    for status in await budget_statuses(db, **kwargs):  # type: ignore[arg-type]
        if status.reached:
            raise BudgetReached(status)
