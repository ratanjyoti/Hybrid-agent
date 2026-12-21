"""Usage and cost (plan 4.5 `GET /usage`, 7.4 "Usage", M8). Every figure is a SQL aggregate over `llm_calls`,
`tasks` and `escalations`: no Python loops over rows."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import Date, Integer, and_, case, cast, distinct, func, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.api.deps import DB, CurrentUser
from app.core.errors import bad_request
from app.core.settings import get_settings
from app.db.models import Escalation, LlmCall, Project, Run, Task
from app.db.models import Session as SessionRow
from app.registry.registry import get_registry

router = APIRouter(tags=["usage"])

MAX_DAYS = 366
SESSION_ROWS = 500
TIERS = ("frontier", "open", "small")


class Kpis(BaseModel):
    spend_usd: Decimal
    calls: int
    tasks: int
    resolved_tasks: int
    cost_per_resolved_task_usd: Decimal | None
    est_frontier_cost_usd: Decimal
    est_saving_usd: Decimal
    escalated_tasks: int
    escalation_rate: float | None
    cache_hit_rate: float | None
    # Token efficiency (ADR 0010). Tokens = prompt (uncached + cache read + cache write) + output + reasoning.
    tokens: int = 0
    tokens_per_resolved_task: int | None = None
    # Spent on attempts that did not count: runs replaced by an escalation, replan or switch, and runs of failed
    # tasks. The "estimated frontier-only cost" assumes the same tokens, so it does not see this waste.
    wasted_tokens: int = 0
    wasted_cost_usd: Decimal = Decimal(0)
    wasted_share: float | None = None
    cached_responses: int = 0  # one-shot calls answered from the response cache (no tokens, no cost)


class DayRow(BaseModel):
    day: date
    frontier_usd: Decimal
    open_usd: Decimal
    small_usd: Decimal
    total_usd: Decimal
    # ADR 0036: a day on the free open models costs $0, so the chart can also show the work in tokens and calls.
    frontier_tokens: int = 0
    open_tokens: int = 0
    small_tokens: int = 0
    tokens: int = 0
    frontier_calls: int = 0
    open_calls: int = 0
    small_calls: int = 0
    calls: int = 0


class ModelRow(BaseModel):
    model_id: str
    display_name: str
    tier: str
    calls: int
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    cost_usd: Decimal


class RoleRow(BaseModel):
    role: str
    calls: int
    cost_usd: Decimal


class SessionUsageRow(BaseModel):
    session_id: str
    title: str
    project_id: str
    cost_usd: Decimal
    tasks_passed: int
    escalations: int
    last_at: datetime


class UsageOut(BaseModel):
    start: date
    end: date
    kpis: Kpis
    by_day: list[DayRow]
    by_model: list[ModelRow]
    by_role: list[RoleRow]
    by_session: list[SessionUsageRow]


def _window(start: date | None, end: date | None) -> tuple[date, date, datetime, datetime]:
    today = datetime.now(UTC).date()
    end = end or today
    start = start or end - timedelta(days=29)
    if start > end:
        raise bad_request("invalid_range", "The start date is after the end date")
    if (end - start).days >= MAX_DAYS:
        raise bad_request("invalid_range", f"Pick at most {MAX_DAYS} days")
    lo = datetime.combine(start, time.min, UTC)
    hi = datetime.combine(end + timedelta(days=1), time.min, UTC)
    return start, end, lo, hi


def _usd(v: object) -> Decimal:
    return Decimal(str(v)) if v is not None else Decimal(0)


@router.get("/usage", response_model=UsageOut)
async def usage(
    db: DB,
    user: CurrentUser,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    project_id: str | None = None,
    session_id: str | None = None,
) -> UsageOut:
    """Aggregates for the Usage page and the session cost popover (`session_id`). Days are UTC."""
    start, end, lo, hi = _window(start, end)
    call_where: list[ColumnElement[bool]] = [LlmCall.created_at >= lo, LlmCall.created_at < hi]
    task_where: list[ColumnElement[bool]] = [Task.created_at >= lo, Task.created_at < hi]
    if not user.is_admin:  # visitors see their own spending only (ADR 0047)
        call_where.append(LlmCall.user_id == user.id)
        task_where.append(
            Task.session_id.in_(
                select(SessionRow.id)
                .join(Project, Project.id == SessionRow.project_id)
                .where(Project.owner_id == user.id)
            )
        )
    if project_id:
        call_where.append(LlmCall.project_id == project_id)
        task_where.append(
            Task.session_id.in_(select(SessionRow.id).where(SessionRow.project_id == project_id))
        )
    if session_id:
        call_where.append(LlmCall.session_id == session_id)
        task_where.append(Task.session_id == session_id)
    elif get_settings().LLM_MODE == "live":
        # Demo runs (LLM_MODE=fake) price the scripted models with made-up prices so the page has data. Once the app
        # runs live, they are not money spent: 2026-12-13 the chart showed USD 0.60 of "frontier" spend that was all
        # fake-frontier from a demo evaluation. A session's own popover still shows its calls.
        call_where.append(LlmCall.model_id.not_like("fake-%"))
    cw = and_(*call_where)
    tw = and_(*task_where)

    tot = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(LlmCall.cost_usd), 0),
                func.coalesce(func.sum(LlmCall.ref_cost_usd), 0),
                func.coalesce(func.sum(LlmCall.cache_read), 0),
                func.coalesce(func.sum(LlmCall.input_uncached + LlmCall.cache_read + LlmCall.cache_write), 0),
            ).where(cw)
        )
    ).one()
    calls, spend, ref, cached, prompt = int(tot[0]), _usd(tot[1]), _usd(tot[2]), int(tot[3]), int(tot[4])

    tokens_of_call = (
        LlmCall.input_uncached
        + LlmCall.cache_read
        + LlmCall.cache_write
        + LlmCall.output_tokens
        + LlmCall.reasoning_tokens
    )
    replaced_runs = select(Escalation.from_run_id).where(Escalation.from_run_id.is_not(None))
    failed_tasks = select(Task.id).where(Task.status == "failed")
    wasted_run = or_(Run.id.in_(replaced_runs), Run.task_id.in_(failed_tasks))
    eff = (
        await db.execute(
            select(
                func.coalesce(func.sum(tokens_of_call), 0),
                func.coalesce(func.sum(case((wasted_run, tokens_of_call), else_=0)), 0),
                func.coalesce(func.sum(case((wasted_run, LlmCall.cost_usd), else_=0)), 0),
                func.coalesce(func.sum(case((LlmCall.status == "cached", 1), else_=0)), 0),
            )
            .select_from(LlmCall)
            # Outer join: a call whose run was deleted with its session still counts (ADR 0042).
            .outerjoin(Run, Run.id == LlmCall.run_id)
            .where(cw)
        )
    ).one()
    tokens, wasted_tokens, wasted_cost, cached_responses = int(eff[0]), int(eff[1]), _usd(eff[2]), int(eff[3])

    escalated = select(Escalation.task_id).where(Escalation.trigger != "STOP")
    tasks_row = (
        await db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(case((Task.status == "passed", 1), else_=0)), 0),
                func.coalesce(func.sum(case((Task.id.in_(escalated), 1), else_=0)), 0),
            ).where(tw)
        )
    ).one()
    n_tasks, resolved, n_escalated = int(tasks_row[0]), int(tasks_row[1]), int(tasks_row[2])

    day = cast(func.date_trunc("day", LlmCall.created_at), Date).label("day")

    def tier_sum(tier: str, value: Any = LlmCall.cost_usd) -> ColumnElement[Any]:
        return func.coalesce(func.sum(case((LlmCall.tier == tier, value), else_=0)), 0)

    days = (
        await db.execute(
            select(
                day,
                *(tier_sum(t) for t in TIERS),
                func.sum(LlmCall.cost_usd),
                *(tier_sum(t, tokens_of_call) for t in TIERS),
                func.coalesce(func.sum(tokens_of_call), 0),
                *(tier_sum(t, 1) for t in TIERS),
                func.count(),
            )
            .where(cw)
            .group_by(day)
            .order_by(day)
        )
    ).all()

    models = (
        await db.execute(
            select(
                LlmCall.model_id,
                func.max(LlmCall.tier),
                func.count(),
                func.sum(LlmCall.input_uncached + LlmCall.cache_write),
                func.sum(LlmCall.cache_read),
                func.sum(LlmCall.output_tokens + LlmCall.reasoning_tokens),
                func.sum(LlmCall.cost_usd),
            )
            .where(cw)
            .group_by(LlmCall.model_id)
            .order_by(func.sum(LlmCall.cost_usd).desc(), func.count().desc())
        )
    ).all()

    roles = (
        await db.execute(
            select(LlmCall.role, func.count(), func.sum(LlmCall.cost_usd))
            .where(cw)
            .group_by(LlmCall.role)
            .order_by(func.sum(LlmCall.cost_usd).desc())
        )
    ).all()

    # Calls of a deleted session have no session_id any more (ADR 0042): they count in the totals, days, models and
    # roles above, but have no row here.
    per_session = (
        select(
            LlmCall.session_id.label("sid"),
            func.sum(LlmCall.cost_usd).label("cost"),
            func.max(LlmCall.created_at).label("last_at"),
        )
        .where(cw, LlmCall.session_id.is_not(None))
        .group_by(LlmCall.session_id)
        .subquery()
    )
    passed = (
        select(func.count())
        .where(Task.session_id == per_session.c.sid, Task.status == "passed")
        .correlate(per_session)
        .scalar_subquery()
    )
    escalations = (
        select(func.count(distinct(Escalation.id)))
        .join(Task, Task.id == Escalation.task_id)
        .where(Task.session_id == per_session.c.sid, Escalation.trigger != "STOP")
        .correlate(per_session)
        .scalar_subquery()
    )
    sessions = (
        await db.execute(
            select(
                per_session.c.sid,
                SessionRow.title,
                SessionRow.project_id,
                per_session.c.cost,
                cast(passed, Integer),
                cast(escalations, Integer),
                per_session.c.last_at,
            )
            .join(SessionRow, SessionRow.id == per_session.c.sid)
            .order_by(per_session.c.cost.desc(), per_session.c.last_at.desc())
            .limit(SESSION_ROWS)
        )
    ).all()

    names = {k: m.display_name for k, m in get_registry().models.items()}
    return UsageOut(
        start=start,
        end=end,
        kpis=Kpis(
            spend_usd=spend,
            calls=calls,
            tasks=n_tasks,
            resolved_tasks=resolved,
            cost_per_resolved_task_usd=(spend / resolved).quantize(Decimal("0.000001")) if resolved else None,
            est_frontier_cost_usd=ref,
            est_saving_usd=max(ref - spend, Decimal(0)),
            escalated_tasks=n_escalated,
            escalation_rate=(n_escalated / n_tasks) if n_tasks else None,
            cache_hit_rate=(cached / prompt) if prompt else None,
            tokens=tokens,
            tokens_per_resolved_task=round(tokens / resolved) if resolved else None,
            wasted_tokens=wasted_tokens,
            wasted_cost_usd=wasted_cost,
            wasted_share=(wasted_tokens / tokens) if tokens else None,
            cached_responses=cached_responses,
        ),
        by_day=[
            DayRow(
                day=d,
                frontier_usd=_usd(f),
                open_usd=_usd(o),
                small_usd=_usd(sm),
                total_usd=_usd(t),
                frontier_tokens=int(ft),
                open_tokens=int(ot),
                small_tokens=int(st),
                tokens=int(tt),
                frontier_calls=int(fc),
                open_calls=int(oc),
                small_calls=int(sc),
                calls=int(tc),
            )
            for d, f, o, sm, t, ft, ot, st, tt, fc, oc, sc, tc in days
        ],
        by_model=[
            ModelRow(
                model_id=m,
                display_name=names.get(m, m),
                tier=tier or "",
                calls=int(n),
                input_tokens=int(i or 0),
                cached_tokens=int(c or 0),
                output_tokens=int(o or 0),
                cost_usd=_usd(cost),
            )
            for m, tier, n, i, c, o, cost in models
        ],
        by_role=[RoleRow(role=r or "", calls=int(n), cost_usd=_usd(c)) for r, n, c in roles],
        by_session=[
            SessionUsageRow(
                session_id=sid,
                title=title,
                project_id=pid,
                cost_usd=_usd(cost),
                tasks_passed=int(p or 0),
                escalations=int(e or 0),
                last_at=last,
            )
            for sid, title, pid, cost, p, e, last in sessions
        ],
    )
