"""Budgets, checked before every model call (plan section 5.11): run, task, session, user and month.

Two checks (ADR 0054):
- check_budgets decides whether work goes on. Work that can only reach free models goes on when a budget is used up:
  its calls add nothing to any budget. On the public site that is "Open only", so a visitor whose paid limit is used up
  can go on with it.
- DbSpendGuard is the hard limit: the model client asks it before every paid call, so no paid call is made once a
  budget of its run is used up, whatever route led to it. It also charges a paid call that broke off."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.settings import Settings, get_settings
from app.db.models import LlmCall, Project, Run, User
from app.db.models import Session as SessionRow
from app.db.session import get_sessionmaker
from app.llm.client import LlmError, LlmRequest
from app.llm.pricing import Costs
from app.llm.records import record_aborted
from app.llm.usage import TokenUsage
from app.registry.overrides import load_overrides
from app.registry.registry import Registry, Selection, get_registry

log = get_logger(__name__)

# A session's policy and the profile it routes with; "auto" uses the registry's default profile.
POLICY_PROFILE = {"frontier_only": "frontier_only", "open_only": "open_only"}
FREE_POLICY = "Open only"  # the composer's name for open_only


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
    def __init__(self, status: BudgetStatus, free_policy: bool = False) -> None:
        """`free_policy`: the "Open only" policy reaches free models only, so it can go on (ADR 0054)."""
        self.status = status
        reached = f"The {status.name} budget of ${status.limit_usd} is reached (spent ${status.spent_usd})."
        if status.name == "user":
            reached = f"Your monthly limit of ${status.limit_usd} is used up (spent ${status.spent_usd})."
        free = f" To go on with the free models now, choose {FREE_POLICY}." if free_policy else ""
        if status.visitor:
            renews = status.name in {"user", "month"}
            super().__init__(
                f"{reached} {'It starts again next month.' if renews else 'Start a new session.'}{free}"
            )
            return
        hint = {
            "run": "the routing budget in backend/config/routing.yaml",
            "task": "TASK_BUDGET_USD in .env",
            "session": "SESSION_BUDGET_USD in .env",
            "month": "MONTHLY_BUDGET_USD in .env",
        }[status.name]
        super().__init__(f"{reached} To continue, raise {hint}.{free}")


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


async def free_session(db: AsyncSession, session_id: str, registry: Registry) -> bool:
    """The session's policy reaches only free models (ADR 0054)."""
    policy = (
        await db.execute(select(SessionRow.policy).where(SessionRow.id == session_id))
    ).scalar_one_or_none()
    return policy is not None and registry.profile_is_free(POLICY_PROFILE.get(policy))


async def check_budgets(db: AsyncSession, *, model_key: str | None = None, **kwargs: object) -> None:
    """Raise BudgetReached for the first budget that is used up (run, task, session, user, month), unless the call is
    free: `model_key`, the model of a run's next step, costs nothing; or, for a call whose model is not chosen yet, the
    session's policy reaches only free models. A paid run is checked whatever the policy says (ADR 0054)."""
    reached = next((s for s in await budget_statuses(db, **kwargs) if s.reached), None)  # type: ignore[arg-type]
    if reached is None:
        return
    settings = kwargs.get("settings")
    s = settings if isinstance(settings, Settings) else None
    registry = get_registry(s).with_overrides(await load_overrides(db))
    if model_key is not None:
        model = registry.models.get(model_key)
        if model is not None and all(ep.is_free for ep in model.endpoints):
            return
    else:
        session_id = kwargs.get("session_id")
        if isinstance(session_id, str) and await free_session(db, session_id, registry):
            return
    raise BudgetReached(reached, free_policy=registry.profile_is_free("open_only"))


def _run_id(run_key: str) -> str:
    """A call's run_key is its run's id, or "<run id>:compaction"."""
    return run_key.split(":", 1)[0]


async def _payer(db: AsyncSession, session_id: str) -> tuple[str, str] | None:
    """(project id, owner id) of a session."""
    row = (
        await db.execute(
            select(SessionRow.project_id, Project.owner_id)
            .join(Project, Project.id == SessionRow.project_id)
            .where(SessionRow.id == session_id)
        )
    ).first()
    return (row[0], row[1]) if row else None


PAYERS_KEPT = 1000


class DbSpendGuard:
    """The model client's hold on paid calls (ADR 0054), set when a worker starts."""

    def __init__(self) -> None:
        # run id -> (project id, owner id), from the check before the call: a call that breaks off because its session
        # is being deleted is still charged to its owner after the session and its runs are gone.
        self._payers: dict[str, tuple[str, str]] = {}

    async def before_paid_call(self, req: LlmRequest, sel: Selection) -> None:
        async with get_sessionmaker()() as db:
            run_id = _run_id(req.run_key)
            run = await db.get(Run, run_id) if run_id else None
            if run is not None and run.id not in self._payers:
                payer = await _payer(db, run.session_id)
                if payer is not None:
                    if len(self._payers) >= PAYERS_KEPT:
                        self._payers.pop(next(iter(self._payers)))
                    self._payers[run.id] = payer
            statuses = await budget_statuses(
                db,
                task_id=run.task_id if run else None,
                session_id=run.session_id if run else None,  # without a run: the month's budget only
            )
            reached = next((s for s in statuses if s.reached), None)
            if reached is None:
                return
            free = get_registry().with_overrides(await load_overrides(db)).profile_is_free("open_only")
        log.info("budget.paid_call_refused", endpoint=sel.endpoint.id, role=req.role, budget=reached.name)
        raise LlmError("budget_reached", str(BudgetReached(reached, free_policy=free)))

    async def lost_spend(self, req: LlmRequest, sel: Selection, usage: TokenUsage, costs: Costs) -> None:
        run_id = _run_id(req.run_key)
        fields: dict[str, Any] = {
            "role": req.role,
            "tier": sel.model.tier,
            "model_id": sel.model_key,
            "endpoint_id": sel.endpoint.id,
            "usage": usage,
            "costs": costs,
        }
        async with get_sessionmaker()() as db:
            run = await db.get(Run, run_id) if run_id else None
            payer = (await _payer(db, run.session_id) if run else None) or self._payers.get(run_id)
            project_id, user_id = payer or (None, None)
            try:
                await record_aborted(
                    db,
                    run_id=run.id if run else None,
                    session_id=run.session_id if run else None,
                    project_id=project_id,
                    user_id=user_id,
                    **fields,
                )
            except IntegrityError:
                # The session was deleted in the meantime: keep the spend, without the links.
                await db.rollback()
                await record_aborted(
                    db, run_id=None, session_id=None, project_id=project_id, user_id=user_id, **fields
                )
        # Without a run or a payer (a connection test) it still counts for the month: llm_calls needs no links.
        log.info("budget.lost_spend_recorded", endpoint=sel.endpoint.id, cost_usd=str(costs.cost_usd))
