"""Evaluations API (plan section 15, `/evals` UI): tasks, estimate, runs (start, list, detail, cancel, report).

A run against real models spends money. The client must send back the estimate the owner saw
(`approved_estimate_usd`) and a cap (`max_usd`); the run stops at the cap and skips the rest.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, CurrentUser
from app.core.errors import bad_request, conflict, not_found
from app.core.settings import get_settings
from app.db.models import EvalResult, EvalRun, Job
from app.evals.estimate import profile_estimate, run_estimate
from app.evals.report import render
from app.evals.runner import summarise_run
from app.evals.tasks import EvalTask, load_tasks
from app.jobs.queue import enqueue
from app.registry.registry import get_registry

router = APIRouter(prefix="/evals", tags=["evals"])

Profile = Literal["hybrid", "frontier_only", "open_only"]
DATASET_RE = re.compile(r"^evals/[A-Za-z0-9_\-/]+$")
ACTIVE = {"queued", "running", "cancelling"}


class EvalTaskOut(BaseModel):
    id: str
    prompt: str
    difficulty: str
    tags: list[str]
    repo: str
    timeout_s: int


class TasksOut(BaseModel):
    dataset: str
    tasks: list[EvalTaskOut]


class EstimateIn(BaseModel):
    dataset: str = "evals/tasks"
    profiles: list[Profile] = Field(min_length=1, max_length=3)
    limit: int = Field(default=10, ge=1, le=500)
    repeats: int = Field(default=1, ge=1, le=10)


class EstimateOut(BaseModel):
    llm_mode: str
    tasks: int
    runs: int
    estimate_usd: Decimal
    per_profile_usd: dict[str, Decimal]


class EvalRunIn(EstimateIn):
    name: str | None = Field(default=None, max_length=200)
    max_usd: Decimal = Field(gt=0, le=Decimal(10_000))
    approved_estimate_usd: Decimal | None = Field(default=None, ge=0)


class EvalResultOut(BaseModel):
    id: str
    task_ref: str
    profile: str
    repeat: int
    status: str
    resolved: bool
    own_verifier_passed: bool
    false_pass: bool
    cost_usd: Decimal
    latency_s: float
    escalations: int
    frontier_token_share: float
    session_id: str | None
    error: str | None


class EvalRunOut(BaseModel):
    id: str
    name: str
    dataset: str
    profiles: list[str]
    limit: int
    repeats: int
    status: str
    max_usd: Decimal
    estimate_usd: Decimal
    cost_usd: Decimal
    llm_mode: str | None
    done: int
    total: int
    created_at: datetime
    summary: dict[str, Any]


class EvalRunDetail(EvalRunOut):
    results: list[EvalResultOut]
    tasks: list[EvalTaskOut]


class EvalRunList(BaseModel):
    items: list[EvalRunOut]


def _dataset(name: str) -> str:
    if not DATASET_RE.match(name) or ".." in name:
        raise bad_request("invalid_dataset", "The dataset must be a folder under evals/")
    return name


def _tasks(dataset: str, limit: int | None = None) -> list[EvalTask]:
    try:
        return load_tasks(_dataset(dataset), limit)
    except FileNotFoundError as exc:
        raise bad_request("invalid_dataset", f"No task files at {dataset}") from exc


def _task_out(t: EvalTask) -> EvalTaskOut:
    return EvalTaskOut(
        id=t.id, prompt=t.prompt, difficulty=t.difficulty, tags=t.tags, repo=t.repo, timeout_s=t.timeout_s
    )


def _estimate(body: EstimateIn) -> EstimateOut:
    tasks = _tasks(body.dataset, body.limit)
    reg = get_registry()
    per = {p: profile_estimate(reg, tasks, p, body.repeats) for p in body.profiles}
    return EstimateOut(
        llm_mode=get_settings().LLM_MODE,
        tasks=len(tasks),
        runs=len(tasks) * len(body.profiles) * body.repeats,
        estimate_usd=run_estimate(reg, tasks, list(body.profiles), body.repeats),
        per_profile_usd=per,
    )


DEAD_JOB = {"failed", "interrupted", "cancelled"}
# Job.last_error of a job the worker lost (jobs/queue.py), in words for the run page.
JOB_REASONS = {
    "worker restarted": "the worker restarted while it was going",
    "no heartbeat": "the worker stopped answering",
}


async def _job(db: DB, run: EvalRun) -> Job | None:
    job_id = (run.summary or {}).get("job_id")
    return await db.get(Job, job_id) if job_id else None


async def _job_dead(db: DB, run: EvalRun) -> bool:
    job = await _job(db, run)
    return job is not None and job.status in DEAD_JOB


def failure_text(last_error: str | None) -> str:
    """Why a run failed, for a run whose runner had no chance to say so (its job died with the worker)."""
    reason = (last_error or "").strip()
    if not reason:
        return "The run stopped before it finished, and no reason was recorded. Start a new run to try again."
    reason = JOB_REASONS.get(reason, reason)
    return f"The run stopped before it finished: {reason}. Start a new run to try again."[:2000]


def ran_tasks(status: str, limit: int, results: list[EvalResult]) -> int:
    """Tasks the run really had. Every item of a finished run left a row (done, error or skipped), so its rows say how
    many tasks there were. Runs started from the CLI before 2026-12-14 stored the requested --limit even when the
    dataset had fewer tasks, and showed "3 / 10" when done (QA pages-config-08)."""
    if status in {"done", "cancelled"} and results:
        return min(limit, len({r.task_ref for r in results}))
    return limit


async def _run_out(db: DB, run: EvalRun, results: list[EvalResult] | None = None) -> EvalRunOut:
    if results is None:
        results = list(
            (await db.execute(select(EvalResult).where(EvalResult.eval_run_id == run.id))).scalars()
        )
    summary = {k: v for k, v in (run.summary or {}).items() if k not in {"owner_id", "job_id"}}
    status = run.status
    needs_job = status in ACTIVE or (status == "failed" and not summary.get("error"))
    job = await _job(db, run) if needs_job else None
    if status in ACTIVE and job is not None and job.status in DEAD_JOB:
        status = "failed"  # the job died with the worker (restart, crash): not running forever
    if status == "failed" and not summary.get("error"):
        # The runner writes its own error; a job lost with the worker leaves the reason only on the job.
        summary["error"] = failure_text(job.last_error if job else None)
    limit = ran_tasks(status, run.limit, results)
    total = len(run.profiles) * limit * run.repeats
    return EvalRunOut(
        id=run.id,
        name=run.name,
        dataset=run.dataset,
        profiles=list(run.profiles),
        limit=limit,
        repeats=run.repeats,
        status=status,
        max_usd=run.max_usd,
        estimate_usd=run.estimate_usd,
        cost_usd=run.cost_usd,
        llm_mode=(run.summary or {}).get("llm_mode"),
        done=len(results),
        total=max(total, len(results)),
        created_at=run.created_at,
        summary=summary,
    )


@router.get("/tasks", response_model=TasksOut)
async def list_tasks(user: CurrentUser, dataset: Annotated[str, Query()] = "evals/tasks") -> TasksOut:
    return TasksOut(dataset=dataset, tasks=[_task_out(t) for t in _tasks(dataset)])


@router.post("/estimate", response_model=EstimateOut)
async def estimate(body: EstimateIn, user: CurrentUser) -> EstimateOut:
    return _estimate(body)


@router.post("", response_model=EvalRunOut, status_code=201)
async def start_run(body: EvalRunIn, db: DB, user: CurrentUser) -> EvalRunOut:
    est = _estimate(body)
    live = est.llm_mode != "fake"
    if live and (body.approved_estimate_usd is None or body.approved_estimate_usd < est.estimate_usd):
        raise bad_request(
            "estimate_not_approved",
            "A run against real models needs the current estimate approved first.",
            {"estimate_usd": str(est.estimate_usd)},
        )
    for active in (await db.execute(select(EvalRun).where(EvalRun.status.in_(ACTIVE)))).scalars():
        if await _job_dead(db, active):
            active.status = "failed"  # left behind by a worker restart: close it instead of blocking
            continue
        raise conflict("eval_running", "Another evaluation run is still going; wait for it or cancel it.")
    run = EvalRun(
        name=(body.name or f"{' vs '.join(body.profiles)} x{est.tasks}").strip()[:200],
        dataset=body.dataset,
        profiles=list(body.profiles),
        limit=est.tasks,
        repeats=body.repeats,
        max_usd=body.max_usd,
        estimate_usd=est.estimate_usd,
        summary={"llm_mode": est.llm_mode, "owner_id": user.id, "source": "ui"},
    )
    db.add(run)
    await db.flush()
    job_id = await enqueue(db, "run_eval", {"eval_run_id": run.id}, commit=False)
    run.summary = {**run.summary, "job_id": job_id}
    await db.commit()
    await db.refresh(run)
    return await _run_out(db, run, [])


@router.get("", response_model=EvalRunList)
async def list_runs(db: DB, user: CurrentUser) -> EvalRunList:
    runs = list((await db.execute(select(EvalRun).order_by(EvalRun.created_at.desc()).limit(100))).scalars())
    return EvalRunList(items=[await _run_out(db, r) for r in runs])


async def _get(db: DB, run_id: str) -> EvalRun:
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise not_found("Evaluation run")
    return run


@router.get("/{run_id}", response_model=EvalRunDetail)
async def get_run(run_id: str, db: DB, user: CurrentUser) -> EvalRunDetail:
    run = await _get(db, run_id)
    results = list(
        (
            await db.execute(
                select(EvalResult)
                .where(EvalResult.eval_run_id == run.id)
                .order_by(EvalResult.task_ref, EvalResult.repeat, EvalResult.profile)
            )
        ).scalars()
    )
    out = await _run_out(db, run, results)
    if out.status in ACTIVE and results:  # partial statistics while it runs
        from app.db.session import get_sessionmaker

        partial = await summarise_run(get_sessionmaker(), run.id)
        out.summary = {**out.summary, **partial, "partial": True}
    try:
        tasks = [_task_out(t) for t in load_tasks(run.dataset, out.limit)]
    except (FileNotFoundError, ValueError):
        tasks = []
    return EvalRunDetail(
        **out.model_dump(),
        tasks=tasks,
        results=[
            EvalResultOut(
                id=r.id,
                task_ref=r.task_ref,
                profile=r.profile,
                repeat=r.repeat,
                status=r.status,
                resolved=r.resolved,
                own_verifier_passed=r.own_verifier_passed,
                false_pass=r.false_pass,
                cost_usd=r.cost_usd,
                latency_s=float(r.latency_s),
                escalations=r.escalations,
                frontier_token_share=float(r.frontier_token_share),
                session_id=r.session_id,
                error=r.error,
            )
            for r in results
        ],
    )


@router.post("/{run_id}/cancel", response_model=EvalRunOut)
async def cancel_run(run_id: str, db: DB, user: CurrentUser) -> EvalRunOut:
    """Stops after the task that is running now; the rest is skipped."""
    run = await _get(db, run_id)
    if run.status in {"queued", "running"}:
        run.status = "cancelling"
        await db.commit()
    return await _run_out(db, run)


@router.get("/{run_id}/report", response_class=PlainTextResponse)
async def report(run_id: str, db: DB, user: CurrentUser) -> str:
    """The Markdown report (the same as the CLI writes to docs/eval_reports/)."""
    detail = await get_run(run_id, db, user)
    data = detail.model_dump()
    data["created_at"] = detail.created_at.isoformat()
    return render(data, [r.model_dump() for r in detail.results])
