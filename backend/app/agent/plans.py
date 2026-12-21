"""Plans (plan 5.5, 5.8): validation and ordering of planner output, approval into task rows, the plan excerpt."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.schemas import PlanResult, PlanTask
from app.core.logging import get_logger
from app.db.models import Plan, Task

log = get_logger(__name__)

MAX_TASKS = 30
SKIPPED_SUMMARY = "Skipped by you"  # a plan task the user skipped after it failed (status cancelled)
SPEC_EXCERPT = 1500
PLAN_EXCERPT = 3000


def clean_tasks(tasks: list[PlanTask]) -> list[PlanTask]:
    """Unique ids, dependencies that exist and point backwards, at most MAX_TASKS. Order is kept."""
    out: list[PlanTask] = []
    seen: set[str] = set()
    for i, t in enumerate(tasks[:MAX_TASKS]):
        key = (t.id or f"t{i + 1}").strip()[:32] or f"t{i + 1}"
        n = i + 1
        while key in seen:  # ids ["t2", "t2"]: the second "t2" must not become "t2" again
            key, n = f"t{n}", n + 1
        deps = [d for d in dict.fromkeys(t.depends_on) if d in seen]
        out.append(t.model_copy(update={"id": key, "depends_on": deps}))
        seen.add(key)
    return out


def new_project_risks(tasks: list[PlanTask]) -> list[PlanTask]:
    """ADR 0045: nothing in a new project is published yet, so no task can break existing callers: `public_api`
    is dropped. Every risk tag sends a task to the frontier executor (routing rule R2), so a wrong one costs money."""
    out: list[PlanTask] = []
    for t in tasks:
        if "public_api" in t.risk_tags:
            log.info("plan.risk_dropped", task=t.id, tag="public_api", why="new project")
            t = t.model_copy(update={"risk_tags": [r for r in t.risk_tags if r != "public_api"]})
        out.append(t)
    return out


def order_tasks[T](items: list[T], key: Any, deps: Any) -> list[T]:
    """Dependency order (Kahn), stable by the given order; a cycle falls back to the given order."""
    by_key = {key(t): t for t in items}
    done: set[str] = set()
    out: list[T] = []
    pending = list(items)
    while pending:
        ready = [t for t in pending if all(d in done or d not in by_key for d in deps(t))]
        if not ready:
            out.extend(pending)
            break
        nxt = ready[0]
        out.append(nxt)
        done.add(key(nxt))
        pending.remove(nxt)
    return out


def plan_summary(plan: PlanResult | Plan) -> str:
    text = " ".join((plan.spec_md or "").split())
    return text[:300] + ("..." if len(text) > 300 else "")


def plan_excerpt(plan: Plan) -> str:
    """Byte-stable for all tasks of the plan: spec summary, plan (cut), ADR titles."""
    parts = [f"# {plan.title}"]
    if plan.spec_md:
        spec = plan.spec_md.strip()
        parts.append("## Spec\n" + (spec[:SPEC_EXCERPT] + "\n[...]" if len(spec) > SPEC_EXCERPT else spec))
    if plan.plan_md:
        body = plan.plan_md.strip()
        parts.append("## Plan\n" + (body[:PLAN_EXCERPT] + "\n[...]" if len(body) > PLAN_EXCERPT else body))
    titles = [str(a.get("title", "")) for a in plan.adrs or [] if isinstance(a, dict) and a.get("title")]
    if titles:
        parts.append("## Decisions\n" + "\n".join(f"- {t}" for t in titles))
    return "\n\n".join(parts)


def proposed_payload(plan: Plan) -> dict[str, Any]:
    return {
        "plan_id": plan.id,
        "title": plan.title,
        "summary": plan_summary(plan),
        "spec_md": plan.spec_md,
        "plan_md": plan.plan_md,
        "adrs": plan.adrs,
        "tasks": plan.tasks,
        "model_id": plan.model_id,
    }


async def store_plan(
    db: AsyncSession, session_id: str, result: PlanResult, model_id: str | None, *, new_project: bool = False
) -> Plan:
    """Supersede older draft plans of the session and store this one as the draft to decide on."""
    await db.execute(
        update(Plan).where(Plan.session_id == session_id, Plan.status == "draft").values(status="superseded")
    )
    tasks = clean_tasks(result.tasks)
    if new_project:
        tasks = new_project_risks(tasks)
    plan = Plan(
        session_id=session_id,
        status="draft",
        title=result.title[:300],
        spec_md=result.spec_md,
        plan_md=result.plan_md,
        adrs=[a.model_dump() for a in result.adrs],
        tasks=[t.model_dump() for t in tasks],
        model_id=model_id,
    )
    db.add(plan)
    await db.flush()
    return plan


async def approve_plan(db: AsyncSession, plan: Plan, edited: list[PlanTask] | None = None) -> list[Task]:
    """Mark the plan approved and create its tasks (pending) in dependency order. The caller commits."""
    items = clean_tasks(edited) if edited else clean_tasks([PlanTask.model_validate(t) for t in plan.tasks])
    items = order_tasks(items, key=lambda t: t.id, deps=lambda t: t.depends_on)
    plan.status = "approved"
    plan.decided_at = datetime.now(UTC)
    plan.tasks = [t.model_dump() for t in items]
    seq = (
        await db.execute(
            select(func.coalesce(func.max(Task.seq), 0)).where(Task.session_id == plan.session_id)
        )
    ).scalar_one()
    rows: list[Task] = []
    for i, t in enumerate(items, start=1):
        row = Task(
            session_id=plan.session_id,
            plan_id=plan.id,
            seq=int(seq) + i,
            key=t.id,
            title=t.title[:300],
            description=t.description,
            type="bugfix" if t.type == "test" else t.type,
            acceptance=[a.model_dump() for a in t.acceptance],
            files_hint=t.files_hint,
            risk_tags=list(t.risk_tags),
            hard=t.hard,
            est_files=t.est_files,
            depends_on=list(t.depends_on),
            status="pending",
        )
        db.add(row)
        rows.append(row)
    await db.flush()
    return rows
