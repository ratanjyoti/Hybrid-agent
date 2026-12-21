"""Plans and tasks (plan 4.5): the session plan, approve (optionally with edited tasks), reject with feedback, task
details (routing, verification stages, escalations), and the decision after a failed task (Retry / Skip / Stop)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.control import clear_stop
from app.agent.plans import SKIPPED_SUMMARY, approve_plan, proposed_payload
from app.agent.schemas import Acceptance, PlanTask
from app.api.deps import DB, CurrentUser
from app.core.errors import bad_request, conflict, not_found
from app.core.limits import check_turns
from app.core.redis import get_redis
from app.db.models import Approval, Escalation, Plan, RoutingDecision, Run, Task, Verification
from app.db.models import Session as SessionRow
from app.events.writer import EventWriter
from app.jobs.queue import enqueue

router = APIRouter(tags=["plans"])


class PlanOut(BaseModel):
    id: str
    status: str
    title: str
    summary: str
    spec_md: str
    plan_md: str
    adrs: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    model_id: str | None
    feedback: str | None
    created_at: datetime
    decided_at: datetime | None


class EditedTask(BaseModel):
    id: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    type: Literal["feature", "bugfix", "refactor", "devops", "docs", "test"] = "feature"
    files_hint: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    acceptance: list[Acceptance] = Field(default_factory=list)
    risk_tags: list[str] = Field(default_factory=list)
    hard: bool = False
    est_files: int = Field(default=1, ge=0)


class ApproveIn(BaseModel):
    edited_tasks: list[EditedTask] | None = Field(default=None, min_length=1, max_length=30)


class RejectIn(BaseModel):
    feedback: str = Field(default="", max_length=4000)


class DecidedOut(BaseModel):
    plan_id: str
    status: str
    job_id: str | None = None


class VerificationOut(BaseModel):
    stage: str
    status: str
    command: str
    output_excerpt: str
    failing_tests: list[str]
    duration_ms: int
    run_id: str | None
    created_at: datetime


class EscalationOut(BaseModel):
    trigger: str
    from_model: str | None
    to_model: str | None
    reason: str
    created_at: datetime


class RunOut(BaseModel):
    id: str
    role: str
    tier: str
    model_id: str
    model_name: str | None = None
    kind: str
    status: str
    outcome: str | None
    steps: int
    cost_usd: Decimal


class TaskDetailOut(BaseModel):
    id: str
    key: str
    plan_id: str | None
    seq: int
    title: str
    description: str
    type: str
    status: str
    acceptance: list[Any]
    risk_tags: list[str]
    hard: bool
    attempts: int
    model_id: str | None
    cost_usd: Decimal
    summary: str | None
    rule_id: str | None
    role: str | None
    reason: str | None
    verifications: list[VerificationOut]
    escalations: list[EscalationOut]
    runs: list[RunOut]


async def _owned_session(db: AsyncSession, user_id: str, session_id: str) -> SessionRow:
    from app.api.sessions import get_owned_session

    return await get_owned_session(db, user_id, session_id)


async def _owned_plan(db: AsyncSession, user_id: str, plan_id: str) -> tuple[Plan, SessionRow]:
    plan = await db.get(Plan, plan_id)
    if plan is None:
        raise not_found("Plan")
    session = await _owned_session(db, user_id, plan.session_id)
    return plan, session


def plan_out(p: Plan) -> PlanOut:
    data = proposed_payload(p)
    return PlanOut(
        id=p.id,
        status=p.status,
        title=p.title,
        summary=data["summary"],
        spec_md=p.spec_md,
        plan_md=p.plan_md,
        adrs=list(p.adrs or []),
        tasks=list(p.tasks or []),
        model_id=p.model_id,
        feedback=p.feedback,
        created_at=p.created_at,
        decided_at=p.decided_at,
    )


async def _check_not_busy(db: AsyncSession, session: SessionRow) -> None:
    from app.api.sessions import _busy

    if await _busy(db, session):
        raise conflict("session_busy", "The agent is still working on this session. Stop it or wait.")


async def start_plan_job(db: AsyncSession, session: SessionRow, payload: dict[str, Any], reason: str) -> str:
    """Enqueue the turn that runs plan tasks (a `run_session_turn` job with `plan_id`; ADR 0007). Caller commits."""
    from app.api.sessions import owner_of

    await check_turns(db, await owner_of(db, session))
    job_id = await enqueue(
        db, "run_session_turn", {"session_id": session.id, **payload}, session_id=session.id, commit=False
    )
    session.status, session.status_reason = "running", None
    session.updated_at = datetime.now(UTC)
    await clear_stop(get_redis(), session.id)
    return job_id


# ---------------------------------------------------------------------- plans
@router.get("/sessions/{session_id}/plan", response_model=PlanOut | None)
async def get_plan(session_id: str, db: DB, user: CurrentUser) -> PlanOut | None:
    """The latest plan of the session (any status), or null."""
    session = await _owned_session(db, user.id, session_id)
    plan = (
        await db.execute(
            select(Plan)
            .where(Plan.session_id == session.id)
            .order_by(Plan.created_at.desc(), Plan.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return plan_out(plan) if plan else None


@router.post("/plans/{plan_id}/approve", response_model=DecidedOut, status_code=202)
async def approve(plan_id: str, body: ApproveIn, db: DB, user: CurrentUser) -> DecidedOut:
    from app.api.sessions import claim_status

    plan, session = await _owned_plan(db, user.id, plan_id)
    if plan.status != "draft":
        raise conflict("plan_decided", f"This plan was already {plan.status}")
    edited = None
    if body.edited_tasks:
        ids = [t.id for t in body.edited_tasks]
        if len(set(ids)) != len(ids):
            raise bad_request("duplicate_task_id", "Two tasks have the same id")
        edited = [PlanTask.model_validate(t.model_dump()) for t in body.edited_tasks]
    await _check_not_busy(db, session)
    # Claim the draft first: two Approve clicks both saw "draft", and each created the tasks and started a turn.
    if not await claim_status(db, Plan, plan.id, "draft", {"status": "approved"}):
        await db.rollback()
        raise conflict("plan_decided", "This plan was already decided")
    await approve_plan(db, plan, edited)
    job_id = await start_plan_job(db, session, {"plan_id": plan.id}, "Plan approved")
    await db.commit()
    writer = EventWriter(session.id)
    await writer.emit("plan.decided", {"plan_id": plan.id, "status": "approved", "tasks": plan.tasks})
    await writer.emit("session.status", {"status": "running", "reason": "Plan approved"})
    return DecidedOut(plan_id=plan.id, status="approved", job_id=job_id)


@router.post("/plans/{plan_id}/reject", response_model=DecidedOut)
async def reject(plan_id: str, body: RejectIn, db: DB, user: CurrentUser) -> DecidedOut:
    """Reject the plan. With feedback, the planner makes a new plan that takes it into account."""
    from app.api.sessions import MessageIn, claim_status, post_message

    plan, session = await _owned_plan(db, user.id, plan_id)
    if plan.status != "draft":
        raise conflict("plan_decided", f"This plan was already {plan.status}")
    if not await claim_status(db, Plan, plan.id, "draft", {"status": "rejected"}):
        await db.rollback()
        raise conflict("plan_decided", "This plan was already decided")
    plan.status = "rejected"
    plan.feedback = body.feedback.strip() or None
    plan.decided_at = datetime.now(UTC)
    job_id = None
    feedback = body.feedback.strip()
    if not feedback:
        session.status, session.status_reason = "idle", None
    await db.commit()
    writer = EventWriter(session.id)
    await writer.emit("plan.decided", {"plan_id": plan.id, "status": "rejected", "feedback": plan.feedback})
    if feedback:
        text = f'/plan Revise the plan "{plan.title}". My feedback: {feedback}'
        accepted = await post_message(db, session, MessageIn(text=text), None)
        job_id = accepted.job_id
    else:
        await writer.emit("session.status", {"status": "idle", "reason": "Plan rejected"})
    return DecidedOut(plan_id=plan.id, status="rejected", job_id=job_id)


# ---------------------------------------------------------------------- task details
@router.get("/sessions/{session_id}/tasks/{task_id}", response_model=TaskDetailOut)
async def task_detail(session_id: str, task_id: str, db: DB, user: CurrentUser) -> TaskDetailOut:
    from app.api.sessions import model_label

    session = await _owned_session(db, user.id, session_id)
    task = await db.get(Task, task_id)
    if task is None or task.session_id != session.id:
        raise not_found("Task")
    decision = (
        await db.execute(
            select(RoutingDecision)
            .where(RoutingDecision.task_id == task.id)
            .order_by(RoutingDecision.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    verifs = (
        await db.execute(
            select(Verification).where(Verification.task_id == task.id).order_by(Verification.created_at)
        )
    ).scalars()
    escs = (
        await db.execute(
            select(Escalation).where(Escalation.task_id == task.id).order_by(Escalation.created_at)
        )
    ).scalars()
    runs = (await db.execute(select(Run).where(Run.task_id == task.id).order_by(Run.started_at))).scalars()
    return TaskDetailOut(
        id=task.id,
        key=task.key,
        plan_id=task.plan_id,
        seq=task.seq,
        title=task.title,
        description=task.description,
        type=task.type,
        status=task.status,
        acceptance=list(task.acceptance or []),
        risk_tags=list(task.risk_tags or []),
        hard=task.hard,
        attempts=task.attempts,
        model_id=task.model_id,
        cost_usd=task.cost_usd,
        summary=task.summary,
        rule_id=decision.rule_id if decision else None,
        role=decision.role if decision else None,
        reason=decision.reason if decision else None,
        verifications=[
            VerificationOut(
                stage=v.stage,
                status=v.status,
                command=v.command,
                output_excerpt=v.output_excerpt[-3000:],
                failing_tests=list(v.failing_tests),
                duration_ms=v.duration_ms,
                run_id=v.run_id,
                created_at=v.created_at,
            )
            for v in verifs
        ],
        escalations=[
            EscalationOut(
                trigger=e.trigger,
                from_model=e.from_model,
                to_model=e.to_model,
                reason=e.reason,
                created_at=e.created_at,
            )
            for e in escs
        ],
        runs=[
            RunOut(
                id=r.id,
                role=r.role,
                tier=r.tier,
                model_id=r.model_id,
                model_name=model_label(r.model_id)[0],
                kind=r.kind,
                status=r.status,
                outcome=r.outcome,
                steps=r.steps,
                cost_usd=r.cost_usd,
            )
            for r in runs
        ],
    )


# ---------------------------------------------------------------------- after a failed task
async def decide_task_failure(
    db: AsyncSession, session: SessionRow, approval: Approval, decision: str
) -> tuple[str, str | None]:
    """Retry with the rescue model, Skip the task (plans only) or Stop. Returns (approval status, job id)."""
    payload = approval.payload or {}
    options = payload.get("options") or ["retry", "stop"]
    if decision not in options:
        raise bad_request("invalid_decision", f"Choose one of: {', '.join(options)}")
    task_id = str(payload.get("task_id") or "")
    plan_id = payload.get("plan_id")
    task = await db.get(Task, task_id)
    if task is None:
        raise not_found("Task")
    approval.payload = {**payload, "decision": decision}
    if decision == "stop":
        if plan_id:
            await db.execute(
                update(Task)
                .where(Task.plan_id == plan_id, Task.status.in_(["pending", "escalated"]))
                .values(status="cancelled", ended_at=datetime.now(UTC))
            )
        session.status, session.status_reason = "idle", "Stopped after a failed task"
        return "denied", None
    await _check_not_busy(db, session)
    if decision == "skip":
        task.status, task.summary = "cancelled", SKIPPED_SUMMARY
        task.ended_at = datetime.now(UTC)
        job_id = await start_plan_job(db, session, {"plan_id": plan_id}, "Task skipped")
        return "allowed", job_id
    task.status = "pending"
    job_id = await start_plan_job(db, session, {"retry_task_id": task.id}, "Retry with the rescue model")
    return "allowed", job_id
