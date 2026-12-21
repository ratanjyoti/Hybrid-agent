"""ORM models for every table in plan section 4.4.

All IDs are ULID strings; timestamps are timestamptz (UTC); JSON columns are jsonb. Child tables cascade on delete from
their project or session, except `llm_calls`: it is the spend record, so its rows outlive their run and session
(ADR 0042).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.ids import new_id
from app.db.base import Base

USD = Numeric(12, 6)


def _id() -> Mapped[str]:
    return mapped_column(String(26), primary_key=True, default=new_id)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _fk(target: str, nullable: bool = False) -> Mapped[Any]:
    return mapped_column(String(26), ForeignKey(target, ondelete="CASCADE"), nullable=nullable)


def _fk_keep(target: str) -> Mapped[Any]:
    """A link that is cleared, not cascaded, when the target is deleted: the row stays (ADR 0042)."""
    return mapped_column(String(26), ForeignKey(target, ondelete="SET NULL"), nullable=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = _id()
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    # The one account from ADMIN_EMAIL. Everyone else signed up and has limits (ADR 0047).
    is_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created()


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = _id()
    owner_id: Mapped[str] = _fk("users.id")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)  # git, zip, empty, local
    repo_url: Mapped[str | None] = mapped_column(Text)  # never contains a token
    default_branch: Mapped[str] = mapped_column(String(200), nullable=False, default="main")
    volume_name: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="importing"
    )  # importing, ready, failed
    error: Mapped[str | None] = mapped_column(Text)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    __table_args__ = (Index("ix_projects_owner_updated", "owner_id", text("updated_at DESC")),)


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = _id()
    project_id: Mapped[str] = _fk("projects.id")
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="New session")
    mode: Mapped[str] = mapped_column(String(8), nullable=False, default="build")  # ask, plan, build
    policy: Mapped[str] = mapped_column(
        String(16), nullable=False, default="auto"
    )  # auto, frontier_only, open_only
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="idle")
    status_reason: Mapped[str | None] = mapped_column(Text)
    branch: Mapped[str | None] = mapped_column(String(200))
    worktree_path: Mapped[str | None] = mapped_column(Text)
    base_commit: Mapped[str | None] = mapped_column(String(64))
    sandbox_container: Mapped[str | None] = mapped_column(String(100))
    last_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    est_frontier_cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    auto_approve_plans: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allow_secret_files: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Running summary of older messages for follow-up turns (ADR 0010); covers messages up to this time.
    history_summary: Mapped[str | None] = mapped_column(Text)
    history_summary_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    __table_args__ = (
        Index("ix_sessions_project_updated", "project_id", text("updated_at DESC")),
        Index("ix_sessions_updated", text("updated_at DESC")),
        Index(
            "ix_sessions_title_trgm",
            "title",
            postgresql_using="gin",
            postgresql_ops={"title": "gin_trgm_ops"},
        ),
    )


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[str] = _id()
    session_id: Mapped[str] = _fk("sessions.id")
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user, assistant, system_note
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_messages_session_created", "session_id", "created_at"),)


class Plan(Base):
    __tablename__ = "plans"
    id: Mapped[str] = _id()
    session_id: Mapped[str] = _fk("sessions.id")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    spec_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    plan_md: Mapped[str] = mapped_column(Text, nullable=False, default="")
    adrs: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    tasks: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    model_id: Mapped[str | None] = mapped_column(String(100))
    feedback: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_plans_session_created", "session_id", "created_at"),)


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[str] = _id()
    session_id: Mapped[str] = _fk("sessions.id")
    plan_id: Mapped[str | None] = _fk("plans.id", nullable=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    key: Mapped[str] = mapped_column(
        String(32), nullable=False, default="t1"
    )  # id inside the plan (t1, t2...)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    acceptance: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    files_hint: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    risk_tags: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    hard: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    est_files: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    cross_module: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    depends_on: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    model_id: Mapped[str | None] = mapped_column(String(100))
    checkpoint_commit: Mapped[str | None] = mapped_column(String(64))
    summary: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_tasks_session_seq", "session_id", "seq"), Index("ix_tasks_status", "status"))


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = _id()
    task_id: Mapped[str | None] = _fk("tasks.id", nullable=True)
    session_id: Mapped[str] = _fk("sessions.id")
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    tier: Mapped[str] = mapped_column(String(16), nullable=False)
    model_id: Mapped[str] = mapped_column(String(100), nullable=False)
    endpoint_id: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # intake, planner, executor, reviewer, ...
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    handoff_in: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    outcome: Mapped[str | None] = mapped_column(String(32))
    rule_id: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = _created()
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("ix_runs_task", "task_id"),
        Index("ix_runs_session_started", "session_id", "started_at"),
    )


class LlmCall(Base):
    __tablename__ = "llm_calls"
    id: Mapped[str] = _id()
    # Spend must survive deleting a session or project (usage history, monthly budget): the links are cleared
    # instead (ADR 0042). project_id has no foreign key, so it keeps the deleted project's id.
    run_id: Mapped[str | None] = _fk_keep("runs.id")
    session_id: Mapped[str | None] = _fk_keep("sessions.id")
    project_id: Mapped[str | None] = mapped_column(String(26))
    # Who spent it (ADR 0047). Kept on the call itself, so deleting a session or project does not reset a user's limit.
    user_id: Mapped[str | None] = _fk_keep("users.id")
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    tier: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    model_id: Mapped[str] = mapped_column(String(100), nullable=False)
    endpoint_id: Mapped[str] = mapped_column(String(100), nullable=False)
    input_uncached: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_read: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_write: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    list_cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    ref_cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ttft_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    error_type: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (
        Index("ix_llm_calls_run", "run_id"),
        Index("ix_llm_calls_created", "created_at"),
        Index("ix_llm_calls_model_created", "model_id", "created_at"),
        Index("ix_llm_calls_session", "session_id"),
        Index("ix_llm_calls_user_created", "user_id", "created_at"),
    )


class SandboxRun(Base):
    """What one start of a hosted sandbox used (ADR 0049). It outlives the sandbox, the project and the user: the sum is
    what the site has left of its free computing time."""

    __tablename__ = "sandbox_runs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # Vercel's id
    user_id: Mapped[str | None] = _fk_keep("users.id")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cpu_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    memory_mb: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    egress_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    __table_args__ = (
        Index("ix_sandbox_runs_started", "started_at"),
        Index("ix_sandbox_runs_user_started", "user_id", "started_at"),
    )


class ToolCall(Base):
    __tablename__ = "tool_calls"
    id: Mapped[str] = _id()
    run_id: Mapped[str] = _fk("runs.id")
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    call_id: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    tool: Mapped[str] = mapped_column(String(32), nullable=False)
    args: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    output_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_tool_calls_run_step", "run_id", "step"),)


class Verification(Base):
    __tablename__ = "verifications"
    id: Mapped[str] = _id()
    task_id: Mapped[str] = _fk("tasks.id")
    run_id: Mapped[str | None] = _fk("runs.id", nullable=True)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    command: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    failing_tests: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    signature: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_verifications_task", "task_id"),)


class RoutingDecision(Base):
    __tablename__ = "routing_decisions"
    id: Mapped[str] = _id()
    task_id: Mapped[str] = _fk("tasks.id")
    rule_id: Mapped[str] = mapped_column(String(32), nullable=False)
    profile: Mapped[str] = mapped_column(String(16), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    model_id: Mapped[str] = mapped_column(String(100), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    features: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    budget: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_routing_decisions_task", "task_id"),)


class Escalation(Base):
    __tablename__ = "escalations"
    id: Mapped[str] = _id()
    task_id: Mapped[str] = _fk("tasks.id")
    from_run_id: Mapped[str | None] = _fk("runs.id", nullable=True)
    to_run_id: Mapped[str | None] = _fk("runs.id", nullable=True)
    trigger: Mapped[str] = mapped_column(String(8), nullable=False)
    from_model: Mapped[str | None] = mapped_column(String(100))
    to_model: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_escalations_task", "task_id"),)


class Approval(Base):
    __tablename__ = "approvals"
    id: Mapped[str] = _id()
    session_id: Mapped[str] = _fk("sessions.id")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # plan, command, merge
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    scope: Mapped[str | None] = mapped_column(String(16))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_approvals_session_status", "session_id", "status"),)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = _fk("sessions.id")
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (UniqueConstraint("session_id", "seq", name="uq_events_session_seq"),)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = _id()
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    locked_by: Mapped[str | None] = mapped_column(String(100))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    session_id: Mapped[str | None] = mapped_column(String(26))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        Index("ix_jobs_status_run_after", "status", "run_after"),
        Index("ix_jobs_session", "session_id"),
    )


class ModelHealth(Base):
    __tablename__ = "model_health"
    endpoint_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    unhealthy_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_rate_5m: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False, default=0)
    p50_latency_ms: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class EvalRun(Base):
    __tablename__ = "eval_runs"
    id: Mapped[str] = _id()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    dataset: Mapped[str] = mapped_column(Text, nullable=False)
    profiles: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    limit: Mapped[int] = mapped_column(Integer, nullable=False)
    max_usd: Mapped[Decimal] = mapped_column(USD, nullable=False)
    repeats: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    estimate_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_eval_runs_created", "created_at"),)


class EvalResult(Base):
    __tablename__ = "eval_results"
    id: Mapped[str] = _id()
    eval_run_id: Mapped[str] = _fk("eval_runs.id")
    task_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    profile: Mapped[str] = mapped_column(String(16), nullable=False)
    repeat: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="done")  # done, skipped, error
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    own_verifier_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cost_usd: Mapped[Decimal] = mapped_column(USD, nullable=False, default=Decimal(0))
    latency_s: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False, default=0)
    escalations: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    frontier_token_share: Mapped[float] = mapped_column(Numeric(6, 4), nullable=False, default=0)
    false_pass: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    session_id: Mapped[str | None] = mapped_column(String(26))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
    __table_args__ = (Index("ix_eval_results_run_task", "eval_run_id", "task_ref"),)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
