"""Sessions, messages, the event stream, stop and resume, approvals (FR-S1 - FR-S9, plan 4.3 - 4.6)."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import slash
from app.agent.clarify import ANSWER_CHARS, CLARIFY_KIND, QUESTION_KIND
from app.agent.control import clear_stop, expire_clarify, request_stop
from app.api.app_settings import load_session_defaults
from app.api.deps import DB, CurrentUser
from app.api.pagination import PageParams, decode_cursor, encode_cursor, parse_dt, parse_id
from app.api.projects import get_owned_project, not_eval
from app.core.errors import bad_request, conflict, not_found
from app.core.limits import check_turns
from app.core.logging import get_logger
from app.core.redis import get_redis
from app.core.settings import get_settings
from app.db.models import Approval, Event, Job, Message, Project, RoutingDecision, Task
from app.db.models import Session as SessionRow
from app.db.session import get_sessionmaker
from app.events.transcript import reduce_events
from app.events.writer import EventWriter, channel
from app.jobs.queue import cancel_session_jobs, enqueue

log = get_logger(__name__)

router = APIRouter(tags=["sessions"])

Mode = Literal["ask", "plan", "build"]
Policy = Literal["auto", "frontier_only", "open_only"]
ACTIVE_JOB = ("queued", "running")
RESUMABLE = ("interrupted", "stopped", "failed")
SSE_HEARTBEAT_S = 15.0
LONG_POLL_QUIET_S = 0.3  # long-poll mode: end the response this long after the last event sent
REPLAY_BATCH = 500
TRANSCRIPT_MAX_EVENTS = 50_000


# ---------------------------------------------------------------------- models
def _check_mention(path: str) -> str:
    p = path.strip().lstrip("@")
    if not p or p.startswith("/") or ".." in p.split("/") or "\\" in p or len(p) > 500:
        raise ValueError(f"not a project-relative path: {path!r}")
    return p


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    mode: Mode | None = None
    policy: Policy | None = None
    mentions: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("mentions")
    @classmethod
    def _mentions(cls, v: list[str]) -> list[str]:
        return [_check_mention(m) for m in v]


class SessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    mode: Mode | None = None
    policy: Policy | None = None
    auto_approve_plans: bool | None = None


class ApprovalOut(BaseModel):
    id: str
    kind: str
    payload: dict[str, Any]
    status: str
    scope: str | None
    created_at: datetime


class SessionOut(BaseModel):
    id: str
    project_id: str
    project_name: str | None = None
    title: str
    mode: str
    policy: str
    status: str
    status_reason: str | None
    branch: str | None
    base_commit: str | None
    last_seq: int
    cost_usd: Decimal
    est_frontier_cost_usd: Decimal
    auto_approve_plans: bool
    created_at: datetime
    updated_at: datetime
    pending_approvals: list[ApprovalOut] = Field(default_factory=list)


class SessionPage(BaseModel):
    items: list[SessionOut]
    next_cursor: str | None


class MessageOut(BaseModel):
    id: str
    role: str
    content: dict[str, Any]
    created_at: datetime


class MessagePage(BaseModel):
    items: list[MessageOut]
    next_cursor: str | None


class Accepted(BaseModel):
    message_id: str
    job_id: str


class SessionCreated(BaseModel):
    session: SessionOut
    message_id: str
    job_id: str


class StopOut(BaseModel):
    status: str


class ResumeOut(BaseModel):
    job_id: str


class ApprovalDecision(BaseModel):
    # allow / deny for commands; retry / skip / stop after a failed task (kind task_failed)
    decision: Literal["allow", "deny", "retry", "skip", "stop"]
    scope: Literal["once", "session"] = "once"
    # ADR 0053: the answer to the agent's question (kind question); deny means "decide yourself"
    answer: str | None = Field(default=None, max_length=ANSWER_CHARS)


class TaskOut(BaseModel):
    id: str
    key: str = ""
    plan_id: str | None = None
    risk_tags: list[str] = Field(default_factory=list)
    hard: bool = False
    rule_id: str | None = None
    reason: str | None = None
    seq: int
    title: str
    type: str
    status: str
    attempts: int
    model_id: str | None
    model_name: str | None = None
    model_tier: str | None = None
    cost_usd: Decimal
    summary: str | None
    started_at: datetime | None
    ended_at: datetime | None


def model_label(model_id: str | None) -> tuple[str | None, str | None]:
    """Display name and tier of a registry model key (None when unknown)."""
    if not model_id:
        return None, None
    from app.registry.registry import get_registry

    try:
        spec = get_registry().models.get(model_id)
    except OSError:
        spec = None
    return (spec.display_name, spec.tier) if spec else (model_id, None)


def to_out(
    s: SessionRow, project_name: str | None = None, approvals: list[Approval] | None = None
) -> SessionOut:
    return SessionOut(
        id=s.id,
        project_id=s.project_id,
        project_name=project_name,
        title=s.title,
        mode=s.mode,
        policy=s.policy,
        status=s.status,
        status_reason=s.status_reason,
        branch=s.branch,
        base_commit=s.base_commit,
        last_seq=s.last_seq,
        cost_usd=s.cost_usd,
        est_frontier_cost_usd=s.est_frontier_cost_usd,
        auto_approve_plans=s.auto_approve_plans,
        created_at=s.created_at,
        updated_at=s.updated_at,
        pending_approvals=[
            ApprovalOut(
                id=a.id,
                kind=a.kind,
                payload=a.payload,
                status=a.status,
                scope=a.scope,
                created_at=a.created_at,
            )
            for a in approvals or []
        ],
    )


async def get_owned_session(db: AsyncSession, user_id: str, session_id: str) -> SessionRow:
    row = (
        await db.execute(
            select(SessionRow)
            .join(Project, Project.id == SessionRow.project_id)
            .where(SessionRow.id == session_id, Project.owner_id == user_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise not_found("Session")
    return row


async def owner_of(db: AsyncSession, session: SessionRow) -> str:
    return (await db.execute(select(Project.owner_id).where(Project.id == session.project_id))).scalar_one()


async def _busy(db: AsyncSession, session: SessionRow) -> bool:
    """A turn is queued, or one is running and has not finished the turn yet.

    The worker sets the session to idle (or stopped, failed) as the last step of a turn, a moment before the job is
    marked done; a message sent in that moment is accepted.
    """
    statuses = set(
        (
            await db.execute(
                select(Job.status).where(
                    Job.session_id == session.id, Job.kind == "run_session_turn", Job.status.in_(ACTIVE_JOB)
                )
            )
        ).scalars()
    )
    return "queued" in statuses or (
        "running" in statuses and session.status in {"running", "waiting_approval"}
    )


async def lock_session_row(db: AsyncSession, session_id: str) -> None:
    """Hold the session row until commit, so requests that start a turn for this session run one after another."""
    await db.execute(select(SessionRow.id).where(SessionRow.id == session_id).with_for_update())


async def claim_status(
    db: AsyncSession, model: Any, row_id: str, expected: Any, values: dict[str, Any]
) -> bool:
    """Set `values` on the row only while its status is one of `expected` (atomic). False: another request changed
    it first, e.g. a double-click on Approve or Resume; a concurrent second request waits for the first to commit,
    then finds the status changed."""
    statuses = [expected] if isinstance(expected, str) else list(expected)
    result = await db.execute(
        update(model)
        .where(model.id == row_id, model.status.in_(statuses))
        .values(**values)
        .returning(model.id)
        .execution_options(synchronize_session="fetch")
    )
    return result.scalar_one_or_none() is not None


def _page_after(stmt: Any, cursor: str | None, ts_col: Any, id_col: Any) -> Any:
    if not cursor:
        return stmt
    ts, rid = decode_cursor(cursor, 2)
    t, row_id = parse_dt(ts), parse_id(rid)
    return stmt.where(or_(ts_col < t, and_(ts_col == t, id_col < row_id)))


# ---------------------------------------------------------------------- posting a message
async def post_message(
    db: AsyncSession,
    session: SessionRow,
    body: MessageIn,
    idempotency_key: str | None,
    *,
    first: bool = False,
    job_key: str | None = None,
) -> Accepted:
    """Store the user message, emit `message.created`, enqueue `run_session_turn` (plan 4.3). `job_key`: the job's
    idempotency key when the caller scopes it itself (a new session: the session id is new on every retry)."""
    key = job_key or (f"turn:{session.id}:{idempotency_key}" if idempotency_key else None)
    if key:
        existing = (await db.execute(select(Job).where(Job.idempotency_key == key))).scalar_one_or_none()
        if existing is not None:
            return Accepted(message_id=str(existing.payload.get("message_id")), job_id=existing.id)
    # One turn at a time: two messages sent at once both saw no queued job and both started a turn. With the row
    # locked, the second waits for the first to commit and then sees its job.
    await lock_session_row(db, session.id)
    if await _busy(db, session):
        raise conflict("session_busy", "The agent is still working on this session. Stop it or wait.")
    await check_turns(db, await owner_of(db, session))
    parsed = slash.parse(body.text)
    if not parsed.text and parsed.command is None:
        raise bad_request("empty_message", "Write a message after the command")
    mode = parsed.mode or body.mode or session.mode
    policy = body.policy or session.policy
    if body.mode:
        session.mode = body.mode
    if body.policy:
        session.policy = body.policy
    mentions = list(dict.fromkeys([*body.mentions, *parsed.mentions]))
    content: dict[str, Any] = {"text": parsed.text, "mode": mode, "policy": policy, "mentions": mentions}
    if parsed.command:
        content["command"] = parsed.command
    if parsed.text != body.text.strip():
        content["raw"] = body.text
    await db.execute(
        update(Approval)
        .where(
            Approval.session_id == session.id, Approval.status == "pending", Approval.kind == "task_failed"
        )
        .values(status="expired", decided_at=datetime.now(UTC))
    )
    message = Message(session_id=session.id, role="user", content=content)
    db.add(message)
    await db.flush()
    payload = {
        "session_id": session.id,
        "message_id": message.id,
        "mode": mode,
        "policy": policy,
        "first": first,
    }
    job_id = await enqueue(
        db, "run_session_turn", payload, idempotency_key=key, session_id=session.id, commit=False
    )
    job = await db.get(Job, job_id)
    if job is not None and job.payload.get("message_id") != message.id:  # lost an idempotency race
        await db.rollback()
        return Accepted(message_id=str(job.payload.get("message_id")), job_id=job_id)
    session.status, session.status_reason = "running", None
    session.updated_at = datetime.now(UTC)
    # message.created commits with the message and the job, so it is always the turn's first event.
    writer = EventWriter(session.id)
    staged = await writer.stage(
        db, "message.created", {"message_id": message.id, "role": "user", "content": content}
    )
    await clear_stop(get_redis(), session.id)  # before the commit: the worker may claim the job at once
    await db.commit()
    await writer.publish(staged)
    return Accepted(message_id=message.id, job_id=job_id)


# ---------------------------------------------------------------------- sessions
@router.get("/projects/{project_id}/sessions", response_model=SessionPage)
async def list_project_sessions(
    project_id: str, db: DB, user: CurrentUser, page: Annotated[PageParams, Depends()]
) -> SessionPage:
    project = await get_owned_project(db, user.id, project_id)
    stmt = select(SessionRow).where(SessionRow.project_id == project.id)
    stmt = _page_after(stmt, page.cursor, SessionRow.updated_at, SessionRow.id)
    rows = (
        (
            await db.execute(
                stmt.order_by(SessionRow.updated_at.desc(), SessionRow.id.desc()).limit(page.limit + 1)
            )
        )
        .scalars()
        .all()
    )
    items = list(rows[: page.limit])
    nxt = encode_cursor([items[-1].updated_at, items[-1].id]) if len(rows) > page.limit else None
    return SessionPage(items=[to_out(s, project.name) for s in items], next_cursor=nxt)


@router.post("/projects/{project_id}/sessions", response_model=SessionCreated, status_code=201)
async def create_session(
    project_id: str,
    body: MessageIn,
    db: DB,
    user: CurrentUser,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)] = None,
) -> SessionCreated:
    project = await get_owned_project(db, user.id, project_id)
    if project.status != "ready":
        raise conflict("project_not_ready", "The project is not ready yet (import still running or failed)")
    # A retried request with the same Idempotency-Key gets the session the first one made, not a second session
    # (the key was scoped to the new session's id, which is different every time, so it never matched).
    key = f"new_session:{project.id}:{idempotency_key}" if idempotency_key else None
    if key and (same := await _session_of_job(db, key)) is not None:
        return SessionCreated(session=to_out(same[0], project.name), **same[1].model_dump())
    parsed = slash.parse(body.text)
    session = SessionRow(
        project_id=project.id,
        title=slash.title_from(parsed.text or body.text),
        mode=body.mode or "build",
        policy=body.policy or "auto",
        auto_approve_plans=(await load_session_defaults(db)).auto_approve_plans,  # Settings page, ADR 0044
    )
    db.add(session)
    await db.flush()
    sid = session.id
    accepted = await post_message(db, session, body, idempotency_key, first=True, job_key=key)
    if key and (same := await _session_of_job(db, key)) is not None and same[0].id != sid:
        return SessionCreated(session=to_out(same[0], project.name), **same[1].model_dump())  # lost a race
    await db.refresh(session)
    return SessionCreated(session=to_out(session, project.name), **accepted.model_dump())


async def _session_of_job(db: AsyncSession, key: str) -> tuple[SessionRow, Accepted] | None:
    job = (await db.execute(select(Job).where(Job.idempotency_key == key))).scalar_one_or_none()
    session = await db.get(SessionRow, job.session_id) if job is not None and job.session_id else None
    if job is None or session is None:
        return None
    return session, Accepted(message_id=str(job.payload.get("message_id")), job_id=job.id)


@router.get("/sessions", response_model=SessionPage)
async def search_sessions(
    db: DB,
    user: CurrentUser,
    page: Annotated[PageParams, Depends()],
    query: Annotated[str, Query(max_length=200)] = "",
) -> SessionPage:
    stmt = (
        select(SessionRow, Project.name)
        .join(Project, Project.id == SessionRow.project_id)
        .where(Project.owner_id == user.id, not_eval())
    )
    q = query.strip()
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(SessionRow.title.ilike(f"%{escaped}%", escape="\\"))
    stmt = _page_after(stmt, page.cursor, SessionRow.updated_at, SessionRow.id)
    rows = (
        await db.execute(
            stmt.order_by(SessionRow.updated_at.desc(), SessionRow.id.desc()).limit(page.limit + 1)
        )
    ).all()
    items = list(rows[: page.limit])
    nxt = encode_cursor([items[-1][0].updated_at, items[-1][0].id]) if len(rows) > page.limit else None
    return SessionPage(items=[to_out(s, name) for s, name in items], next_cursor=nxt)


@router.get("/sessions/{session_id}", response_model=SessionOut)
async def get_session(session_id: str, db: DB, user: CurrentUser) -> SessionOut:
    session = await get_owned_session(db, user.id, session_id)
    project = await db.get(Project, session.project_id)
    approvals = list(
        (
            await db.execute(
                select(Approval)
                .where(Approval.session_id == session.id, Approval.status == "pending")
                .order_by(Approval.created_at)
            )
        ).scalars()
    )
    return to_out(session, project.name if project else None, approvals)


@router.patch("/sessions/{session_id}", response_model=SessionOut)
async def patch_session(session_id: str, body: SessionPatch, db: DB, user: CurrentUser) -> SessionOut:
    session = await get_owned_session(db, user.id, session_id)
    for name, value in body.model_dump(exclude_none=True).items():
        setattr(session, name, value.strip() if isinstance(value, str) and name == "title" else value)
    session.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(session)
    return to_out(session)


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, db: DB, user: CurrentUser) -> None:
    session = await get_owned_session(db, user.id, session_id)
    sid, pid = session.id, session.project_id
    await cancel_session_jobs(db, sid)
    await request_stop(get_redis(), sid)
    await db.execute(delete(SessionRow).where(SessionRow.id == sid))
    await enqueue(db, "cleanup_session", {"session_id": sid, "project_id": pid}, commit=False)
    await db.commit()
    log.info("session.deleted", session_id=sid)


@router.get("/sessions/{session_id}/tasks", response_model=list[TaskOut])
async def list_tasks(session_id: str, db: DB, user: CurrentUser) -> list[TaskOut]:
    session = await get_owned_session(db, user.id, session_id)
    rows = (
        (await db.execute(select(Task).where(Task.session_id == session.id).order_by(Task.seq)))
        .scalars()
        .all()
    )
    decisions: dict[str, RoutingDecision] = {}
    if rows:
        for d in (
            await db.execute(
                select(RoutingDecision)
                .where(RoutingDecision.task_id.in_([t.id for t in rows]))
                .order_by(RoutingDecision.created_at)
            )
        ).scalars():
            decisions[d.task_id] = d  # the latest decision wins
    return [
        TaskOut(
            id=t.id,
            key=t.key,
            plan_id=t.plan_id,
            risk_tags=list(t.risk_tags or []),
            hard=t.hard,
            rule_id=decisions[t.id].rule_id if t.id in decisions else None,
            reason=decisions[t.id].reason if t.id in decisions else None,
            seq=t.seq,
            title=t.title,
            type=t.type,
            status=t.status,
            attempts=t.attempts,
            model_id=t.model_id,
            model_name=model_label(t.model_id)[0],
            model_tier=model_label(t.model_id)[1],
            cost_usd=t.cost_usd,
            summary=t.summary,
            started_at=t.started_at,
            ended_at=t.ended_at,
        )
        for t in rows
    ]


# ---------------------------------------------------------------------- messages, stop, resume
@router.post("/sessions/{session_id}/messages", response_model=Accepted, status_code=202)
async def send_message(
    session_id: str,
    body: MessageIn,
    db: DB,
    user: CurrentUser,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=200)] = None,
) -> Accepted:
    session = await get_owned_session(db, user.id, session_id)
    return await post_message(db, session, body, idempotency_key)


@router.get("/sessions/{session_id}/messages", response_model=MessagePage)
async def list_messages(
    session_id: str, db: DB, user: CurrentUser, page: Annotated[PageParams, Depends()]
) -> MessagePage:
    """Newest first; pass `next_cursor` for older messages."""
    session = await get_owned_session(db, user.id, session_id)
    stmt = select(Message).where(Message.session_id == session.id)
    stmt = _page_after(stmt, page.cursor, Message.created_at, Message.id)
    rows = (
        (await db.execute(stmt.order_by(Message.created_at.desc(), Message.id.desc()).limit(page.limit + 1)))
        .scalars()
        .all()
    )
    items = list(rows[: page.limit])
    nxt = encode_cursor([items[-1].created_at, items[-1].id]) if len(rows) > page.limit else None
    return MessagePage(
        items=[MessageOut(id=m.id, role=m.role, content=m.content, created_at=m.created_at) for m in items],
        next_cursor=nxt,
    )


@router.post("/sessions/{session_id}/stop", response_model=StopOut)
async def stop_session(session_id: str, db: DB, user: CurrentUser) -> StopOut:
    """Stop the running turn (the worker reacts within 2 s) and cancel queued ones."""
    session = await get_owned_session(db, user.id, session_id)
    await request_stop(get_redis(), session.id)
    # ADR 0053: a question asked before the work waits with no job; Stop withdraws it.
    expired = await expire_clarify(db, session.id)
    if expired:
        await db.commit()
        for row in expired:
            await EventWriter(session.id).emit(
                "approval.decided",
                {"approval_id": row.id, "kind": row.kind, "payload": row.payload, "status": "expired"},
            )
    running = (
        await db.execute(
            select(Job.id).where(
                Job.session_id == session.id, Job.kind == "run_session_turn", Job.status == "running"
            )
        )
    ).first()
    cancelled = await cancel_session_jobs(db, session.id)
    if running is not None:
        return StopOut(status="stopping")
    if cancelled or session.status in {"running", "waiting_approval"}:
        session.status, session.status_reason = "stopped", "Stopped by you"
        await db.commit()
        await EventWriter(session.id).emit(
            "session.status", {"status": "stopped", "reason": "Stopped by you"}
        )
    return StopOut(status=session.status)


@router.post("/sessions/{session_id}/resume", response_model=ResumeOut, status_code=202)
async def resume_session(session_id: str, db: DB, user: CurrentUser) -> ResumeOut:
    """Run the last turn again; the worktree keeps the changes made before the interruption (FR-S9)."""
    session = await get_owned_session(db, user.id, session_id)
    if session.status not in RESUMABLE:
        raise conflict(
            "not_resumable", f"The session is {session.status}; only an interrupted turn can resume"
        )
    if await _busy(db, session):
        raise conflict("session_busy", "The agent is already working on this session")
    message = (
        await db.execute(
            select(Message)
            .where(Message.session_id == session.id, Message.role == "user")
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if message is None:
        raise conflict("nothing_to_resume", "The session has no message to resume")
    await check_turns(db, user.id)
    if not await claim_status(db, SessionRow, session.id, RESUMABLE, {"status": "running"}):
        await db.rollback()
        raise conflict("not_resumable", "The session was resumed already")
    job_id = await enqueue(
        db,
        "run_session_turn",
        {"session_id": session.id, "message_id": message.id, "resume": True},
        session_id=session.id,
        commit=False,
    )
    session.status, session.status_reason = "running", None
    await clear_stop(get_redis(), session.id)
    await db.commit()
    await EventWriter(session.id).emit("session.status", {"status": "running", "reason": "Resumed"})
    return ResumeOut(job_id=job_id)


# ---------------------------------------------------------------------- approvals
@router.post("/approvals/{approval_id}", response_model=ApprovalOut)
async def decide_approval(approval_id: str, body: ApprovalDecision, db: DB, user: CurrentUser) -> ApprovalOut:
    approval = await db.get(Approval, approval_id)
    if approval is None:
        raise not_found("Approval")
    session = await get_owned_session(db, user.id, approval.session_id)
    if approval.status != "pending":
        raise conflict("approval_decided", f"This request was already {approval.status}")
    if approval.kind == CLARIFY_KIND:  # ADR 0053: the next message is the answer; it starts the work
        raise conflict("answer_with_message", "Answer the agent's question with a message")
    answer = (body.answer or "").strip()
    if approval.kind == QUESTION_KIND and body.decision == "allow" and not answer:
        raise bad_request("empty_answer", "Write an answer, or let the agent decide")
    # Claim it first: two clicks on Retry (or Retry and Skip) both saw "pending" and each started a turn.
    if not await claim_status(db, Approval, approval.id, "pending", {"decided_at": datetime.now(UTC)}):
        await db.rollback()
        raise conflict("approval_decided", "This request was already decided")
    job_id = None
    if approval.kind == "task_failed":
        from app.api.plans import decide_task_failure

        approval.status, job_id = await decide_task_failure(db, session, approval, body.decision)
    elif body.decision in {"allow", "deny"}:
        approval.status = "allowed" if body.decision == "allow" else "denied"
        if approval.kind == QUESTION_KIND and approval.status == "allowed":
            approval.payload = {**(approval.payload or {}), "answer": answer}
    else:
        raise bad_request("invalid_decision", "Choose allow or deny")
    approval.scope = body.scope
    approval.decided_at = datetime.now(UTC)
    out = ApprovalOut(
        id=approval.id,
        kind=approval.kind,
        payload=approval.payload,
        status=approval.status,
        scope=approval.scope,
        created_at=approval.created_at,
    )
    session_id = approval.session_id
    await db.commit()
    await EventWriter(session_id).emit(
        "approval.decided",
        {
            "approval_id": out.id,
            "kind": out.kind,
            "payload": out.payload,
            "status": out.status,
            "scope": out.scope,
        },
    )
    if approval.kind == "task_failed":
        status = "running" if job_id else "idle"
        reason = "Continuing" if job_id else "Stopped after a failed task"
        await EventWriter(session_id).emit("session.status", {"status": status, "reason": reason})
    return out


# ---------------------------------------------------------------------- transcript and events
@router.get("/sessions/{session_id}/transcript")
async def transcript(
    session_id: str, db: DB, user: CurrentUser, after_seq: Annotated[int, Query(ge=0)] = 0
) -> dict[str, Any]:
    session = await get_owned_session(db, user.id, session_id)
    rows = (
        await db.execute(
            select(Event.seq, Event.type, Event.payload)
            .where(Event.session_id == session.id, Event.seq > after_seq)
            .order_by(Event.seq)
            .limit(TRANSCRIPT_MAX_EVENTS)
        )
    ).all()
    result = reduce_events([(r.seq, r.type, r.payload) for r in rows]).to_dict()
    result["status"] = session.status
    result["status_reason"] = session.status_reason
    return result


def sse_format(seq: int, event_type: str, payload: Any) -> str:
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return f"id: {seq}\nevent: {event_type}\ndata: {data}\n\n"


async def _replay(session_id: str, after: int) -> AsyncIterator[tuple[int, str, Any]]:
    """Stored events after `after`, in batches, each batch on a short-lived connection."""
    last = after
    while True:
        async with get_sessionmaker()() as db:
            rows = (
                await db.execute(
                    select(Event.seq, Event.type, Event.payload)
                    .where(Event.session_id == session_id, Event.seq > last)
                    .order_by(Event.seq)
                    .limit(REPLAY_BATCH)
                )
            ).all()
        for r in rows:
            yield r.seq, r.type, r.payload
            last = r.seq
        if len(rows) < REPLAY_BATCH:
            return


async def event_stream(
    session_id: str, after: int, heartbeat_s: float | None = None, long_poll_s: float = 0.0
) -> AsyncIterator[str]:
    """Replay stored events after `after`, then follow the Redis channel; fill any gap from the table.

    Subscribing before the replay means no event can fall between the two. Events published by several processes
    can arrive out of order; a gap (seq > last + 1) is filled from the table, where every published event already is.

    With `long_poll_s` > 0 (ADR 0019) the response ends once it has sent events and the channel has been quiet for
    LONG_POLL_QUIET_S, or after `long_poll_s` seconds; the client asks again from its last seq, so nothing is lost.
    """
    beat = heartbeat_s if heartbeat_s is not None else SSE_HEARTBEAT_S
    deadline = time.monotonic() + long_poll_s if long_poll_s > 0 else None
    pubsub = get_redis().pubsub()
    await pubsub.subscribe(channel(session_id))
    last = after
    try:
        yield "retry: 2000\n\n"
        async for seq, type_, payload in _replay(session_id, last):
            yield sse_format(seq, type_, payload)
            last = seq
        sent = last > after
        wrote = time.monotonic()
        while True:
            wait = beat
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                wait = min(wait, left, LONG_POLL_QUIET_S) if sent else min(wait, left)
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=wait)
            if msg is None:  # a timeout, or the subscribe confirmation
                if deadline is not None and sent:
                    return
                if time.monotonic() - wrote >= beat:
                    yield ": ping\n\n"
                    wrote = time.monotonic()
                continue
            try:
                data = json.loads(msg["data"])
                seq = int(data["seq"])
            except (ValueError, KeyError, TypeError):
                continue
            if seq <= last:
                continue
            if seq > last + 1:
                async for s, t, p in _replay(session_id, last):
                    yield sse_format(s, t, p)
                    last, sent = s, True
                if seq <= last:
                    continue
            yield sse_format(seq, data["type"], data["payload"])
            last, wrote, sent = seq, time.monotonic(), True
    finally:
        try:
            await pubsub.unsubscribe()
            await pubsub.aclose()
        except Exception as exc:  # the client is gone; nothing to tell it
            log.debug("sse.close_failed", error_type=type(exc).__name__)


@router.get("/sessions/{session_id}/events")
async def session_events(
    session_id: str,
    db: DB,
    user: CurrentUser,
    after: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", max_length=30)] = None,
) -> StreamingResponse:
    """Server-sent events (plan 4.6): `id` is the per-session seq; `Last-Event-ID` (or `?after=`) resumes."""
    session = await get_owned_session(db, user.id, session_id)
    start = after
    if last_event_id:
        try:
            start = max(start, int(last_event_id))
        except ValueError as exc:
            raise bad_request("bad_last_event_id", "Last-Event-ID must be a number") from exc
    sid = session.id
    await db.close()  # do not hold a pooled connection for the life of the stream
    return StreamingResponse(
        event_stream(sid, start, long_poll_s=get_settings().SSE_LONG_POLL_S),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
