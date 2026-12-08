"""Task orchestration (plan 5.5 `run_task`): route, run, verify, review, then reflect, escalate, replan or stop.

run = start_run(decision)
loop:
  outcome = run.loop()
  cancelled / error / budget stop -> end
  blocked(plan_conflict) -> E3 replan (once), route again, new run
  loop / budget / context / tool errors -> E4-E7 (escalate, switch or stop)
  finished -> verifier ladder -> review (E8) -> passed: checkpoint commit
              failed: E1 reflect in the same run (new signature, attempts left) or E2 escalate
Escalation = close the run, build a handoff, record `escalations`, start a new run on another role or endpoint.
Stop = the task fails; the caller offers Retry with the rescue model / Skip / Stop.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.agent.context import TaskBrief
from app.agent.escalation import ESCALATE_TO, Action, TaskHistory, after_check_failure, escalate, trigger_for
from app.agent.handoff import build_handoff, parse_bullets, run_log
from app.agent.loop import Outcome, OutcomeKind, RunCancelled, RunState
from app.agent.prompts import load
from app.agent.review import blocking, review_excerpt, review_feedback, review_message, review_reason
from app.agent.runner import ActiveRun, ExecutorJob, RunReport, SandboxHandle
from app.agent.schemas import Handoff, PlanTask, ReviewResult, schema_block
from app.agent.verifier import StageResult, VerificationReport, Verifier
from app.core.logging import get_logger
from app.db.models import Escalation, RoutingDecision, Task, Verification
from app.llm.client import LlmError
from app.registry.registry import NoModelAvailable
from app.router.engine import RouteDecision, TaskFeatures
from app.sandbox.workspace import Workspace

if TYPE_CHECKING:
    from app.agent.session_turn import SessionTurn

log = get_logger(__name__)


@dataclass
class TaskOutcome:
    status: str  # passed, failed, blocked, cancelled
    outcome: Outcome
    stopped: bool = False  # Stop (plan 5.4): offer Retry with the rescue model / Skip / Stop
    reason: str = ""
    summary: str = ""
    tests: dict[str, Any] | None = None
    tried: list[str] = field(default_factory=list)


def features_of(task: Task, mode: str, policy: str, languages: list[str]) -> TaskFeatures:
    return TaskFeatures(
        type=task.type,
        risk_tags=list(task.risk_tags or []),
        hard=task.hard,
        est_files=task.est_files,
        cross_module=task.cross_module,
        stage="execute",
        mode=mode,
        policy=policy,
        languages=languages,
    )


class TaskRunner:
    def __init__(self, turn: SessionTurn, sandbox: SandboxHandle) -> None:
        self.turn = turn
        self.sandbox = sandbox
        self.deps = turn.deps
        self.events = turn.events
        self.ws = Workspace(sandbox.manager, turn.project_id)
        self.verifier = Verifier(
            sandbox.manager,
            sandbox.container,
            sandbox.root,
            sandbox.verify,
            events=turn.events,
            cancel=turn.cancel,
            sessionmaker=turn.deps.sessionmaker,
        )

    # ------------------------------------------------------------------ routing
    async def route_features(self, task: Task) -> TaskFeatures:
        return features_of(
            task, self.turn.mode, self.turn.policy, list(self.turn.settings.get("languages") or [])
        )

    async def last_failure(self, task: Task) -> StageResult | None:
        async with self.deps.sessionmaker() as db:
            row = (
                await db.execute(
                    select(Verification)
                    .where(Verification.task_id == task.id, Verification.status.in_(["failed", "error"]))
                    .order_by(Verification.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return StageResult(
            row.stage, row.status, row.command, row.output_excerpt, list(row.failing_tests), row.signature
        )

    async def route(self, task: Task) -> RouteDecision:
        f = await self.route_features(task)
        decision = self.deps.router.route(f)
        await self.record_decision(task, decision, f)
        return decision

    async def record_decision(self, task: Task, decision: RouteDecision, f: TaskFeatures) -> None:
        async with self.deps.sessionmaker() as db:
            db.add(
                RoutingDecision(
                    task_id=task.id,
                    rule_id=decision.rule_id,
                    profile=self.deps.client.registry.active_profile(self.turn.profile),
                    role=decision.role,
                    model_id="",
                    reason=decision.reason,
                    features=f.__dict__,
                    budget=decision.budget.model_dump(mode="json"),
                )
            )
            await db.commit()
        await self.events.emit(
            "routing.decision",
            {
                "task_id": task.id,
                "rule_id": decision.rule_id,
                "role": decision.role,
                "model_id": None,  # run.started names the model the registry picked
                "reason": decision.reason,
                "budget": decision.budget.model_dump(mode="json"),
            },
        )

    # ------------------------------------------------------------------ task rows
    async def set_task(self, task: Task, **fields: Any) -> Task:
        async with self.deps.sessionmaker() as db:
            row = await db.get(Task, task.id)
            if row is None:
                return task
            for k, v in fields.items():
                setattr(row, k, v)
            await db.commit()
            await db.refresh(row)
            task = row
        await self.events.emit(
            "task.status",
            {
                "task_id": task.id,
                "seq": task.seq,
                "title": task.title,
                "status": task.status,
                "model_id": task.model_id,
                "attempts": task.attempts,
                "cost_usd": task.cost_usd if task.cost_usd is not None else Decimal(0),
                "plan_id": task.plan_id,
                "key": task.key,
            },
        )
        return task

    def brief(self, task: Task) -> TaskBrief:
        desc = [task.description or ""]
        if self.turn.text.strip() and self.turn.text.strip() not in (task.description or ""):
            # Plan tasks and replanned tasks keep the user's own words next to the task text.
            desc.append("## User request\n" + self.turn.text)
        if self.turn.resume:
            from app.agent.session_turn import RESUME_NOTE

            desc.append(RESUME_NOTE)
        if self.turn.history and not task.plan_id:
            desc.append(self.turn.history)
        acceptance = []
        for a in task.acceptance or []:
            if isinstance(a, dict):
                acceptance.append(f"{a.get('kind', 'command')}: {a.get('value', '')}")
            else:
                acceptance.append(str(a))
        return TaskBrief(
            title=task.title,
            description="\n\n".join(d for d in desc if d.strip()),
            acceptance=acceptance,
            files_hint=list(task.files_hint or []) + [m for m in self.turn.mentions if not task.plan_id],
            key=task.key if task.plan_id else "",
        )

    # ------------------------------------------------------------------ the task loop
    async def run_task(
        self,
        task: Task,
        decision: RouteDecision,
        *,
        plan_excerpt: str = "",
        handoff: Handoff | None = None,
        trigger: str | None = None,
    ) -> TaskOutcome:
        history = TaskHistory()
        seen: set[str] = set()
        role, budget = decision.role, decision.budget
        rule_id, reason, review_required = decision.rule_id, decision.reason, decision.review == "required"
        pending: Action | None = (
            Action("rescue", trigger, role, "retry with the rescue model") if trigger else None
        )
        from_run: str | None = None
        from_model = ""
        tried: list[str] = []
        last_outcome = Outcome(OutcomeKind.ERROR, error_code="internal")
        last_tests: dict[str, Any] | None = None
        task = await self.set_task(task, status="running", started_at=task.started_at or datetime.now(UTC))

        while True:
            job = ExecutorJob(
                session_id=self.turn.session_id,
                project_id=self.turn.project_id,
                task_id=task.id,
                role=role,
                task=self.brief(task),
                budget=budget,
                plan_excerpt=plan_excerpt,
                handoff=handoff,
                profile=self.turn.profile,
                rule_id=rule_id,
                reason=reason,
            )
            active = await self.turn.start(job, self.sandbox)
            if isinstance(active, RunReport):
                task = await self.set_task(task, status="failed", ended_at=datetime.now(UTC))
                return TaskOutcome("failed", active.outcome, reason=active.outcome.reason or "", tried=tried)
            history.roles.append(role)
            if pending is not None:
                await self.record_escalation(
                    task, pending, from_run, active.run_id, from_model, active.state.model_key
                )
                pending = None
            attempts = 1
            task = await self.set_task(
                task, status="running", attempts=task.attempts + 1, model_id=active.state.model_key
            )
            tried.append(f"{active.display_name} ({role.replace('_', ' ')})")

            action: Action | None = None
            failed_stage: StageResult | None = None
            while True:
                outcome = await active.loop()
                last_outcome = outcome
                if outcome.kind == OutcomeKind.CANCELLED:
                    await active.close(outcome)
                    task = await self.set_task(task, status="cancelled", ended_at=datetime.now(UTC))
                    return TaskOutcome("cancelled", outcome, tried=tried)
                if outcome.kind in {OutcomeKind.ERROR, OutcomeKind.BUDGET_STOP}:
                    await active.close(outcome)
                    task = await self.set_task(task, status="failed", ended_at=datetime.now(UTC))
                    return TaskOutcome(
                        "failed",
                        outcome,
                        stopped=outcome.kind
                        == OutcomeKind.BUDGET_STOP,  # Stop (plan 5.4): ask what to do next
                        reason=outcome.reason or "",
                        tried=tried,
                    )
                if outcome.kind == OutcomeKind.BLOCKED:
                    if outcome.reason == "plan_conflict":
                        action = escalate("E3", role, history, detail=outcome.summary[:200])
                        break
                    await active.close(outcome)
                    task = await self.set_task(
                        task,
                        status="blocked",
                        summary=outcome.summary[:4000] or None,
                        ended_at=datetime.now(UTC),
                    )
                    return TaskOutcome("blocked", outcome, summary=outcome.summary, tried=tried)
                trig = trigger_for(outcome.kind)
                if trig is not None:
                    action = escalate(trig, role, history, detail=outcome.reason or "")
                    break

                # FINISHED: verify, then review.
                task = await self.set_task(task, status="verifying")
                report = await self.verifier.run(task.id, active.run_id, list(task.acceptance or []))
                last_tests = report.tests or last_tests
                signature, feedback, is_review = report.signature, report.feedback(), False
                failed_stage = report.failed
                if report.passed:
                    review = await self.review(task, active, review_required, plan_excerpt)
                    if review is None or not (blocking(review) or review.verdict == "plan_conflict"):
                        await active.close(outcome)
                        checkpoint = await self.ws.checkpoint(
                            self.sandbox.container, self.turn.session_id, f"agent: {task.title}"[:200]
                        )
                        summary = outcome.summary or active.state.final_text
                        task = await self.set_task(
                            task,
                            status="passed",
                            summary=summary[:4000] or None,
                            checkpoint_commit=checkpoint or task.checkpoint_commit,
                            ended_at=datetime.now(UTC),
                        )
                        return TaskOutcome("passed", outcome, summary=summary, tests=last_tests, tried=tried)
                    if review.verdict == "plan_conflict":
                        action = escalate("E3", role, history, detail="the reviewer reported a plan conflict")
                        break
                    signature = hashlib.sha1(
                        review_excerpt(review).encode(), usedforsecurity=False
                    ).hexdigest()
                    feedback, is_review = review_feedback(review), True
                    failed_stage = StageResult("review", "failed", excerpt=review_excerpt(review))
                action = after_check_failure(
                    signature, seen, attempts, budget.max_attempts, role, review=is_review
                )
                seen.add(signature)
                if action.kind == "reflect":
                    attempts += 1
                    task = await self.set_task(task, status="running", attempts=task.attempts + 1)
                    active.append_user(feedback)
                    continue
                break

            # Leave this run.
            closed = await active.close(last_outcome)
            assert action is not None
            from_run, from_model = active.run_id, active.state.model_key
            if action.kind == "stop":
                task = await self.set_task(task, status="failed", ended_at=datetime.now(UTC))
                await self.record_escalation(task, action, from_run, None, from_model, None)
                return TaskOutcome(
                    "failed", last_outcome, stopped=True, reason=action.reason, tests=last_tests, tried=tried
                )
            if action.kind == "replan":
                history.replans += 1
                await self.record_escalation(task, action, from_run, None, from_model, "planner")
                task = await self.replan(task, last_outcome, plan_excerpt)
                decision = await self.route(task)
                role, budget, rule_id, reason = (
                    decision.role,
                    decision.budget,
                    decision.rule_id,
                    decision.reason,
                )
                review_required = decision.review == "required"
                handoff = None
                seen.clear()
                continue
            if action.kind == "switch":
                history.switches += 1
            else:
                role = action.role or ESCALATE_TO
                budget = self.deps.router.budget_for(role)
                rule_id, reason = action.trigger, f"{action.trigger}: {action.reason}"
            pending = action
            task = await self.set_task(task, status="escalated")
            handoff = await self.handoff(
                task, closed.state, failed_stage, sorted(seen), action.trigger, plan_excerpt
            )

    # ------------------------------------------------------------------ escalation records
    async def record_escalation(
        self,
        task: Task,
        action: Action,
        from_run: str | None,
        to_run: str | None,
        from_model: str | None,
        to_model: str | None,
    ) -> None:
        trigger = action.trigger or "E2"
        if action.kind == "stop":
            trigger = "STOP"
        async with self.deps.sessionmaker() as db:
            db.add(
                Escalation(
                    task_id=task.id,
                    from_run_id=from_run,
                    to_run_id=to_run,
                    trigger=trigger,
                    from_model=from_model or None,
                    to_model=to_model,
                    reason=action.reason,
                )
            )
            await db.commit()
        await self.events.emit(
            "escalation",
            {
                "task_id": task.id,
                "trigger": trigger,
                "action": action.kind,
                "from_model": from_model or None,
                "to_model": to_model,
                "reason": action.reason,
            },
        )

    async def handoff(
        self,
        task: Task,
        state: RunState | None,
        failed: StageResult | None,
        signatures: list[str],
        trigger: str,
        plan_excerpt: str,
    ) -> Handoff:
        try:
            diff = await self.ws.pending_diff(self.sandbox.container, self.turn.session_id)
        except Exception as exc:  # the handoff is best effort; a missing diff must not stop the task
            log.warning("handoff.diff_failed", error_type=type(exc).__name__)
            diff = ""
        approaches = await self.approaches(task, state) if state is not None else []
        return build_handoff(
            task={
                "id": task.key,
                "title": task.title,
                "description": task.description,
                "acceptance": task.acceptance,
            },
            plan_excerpt=plan_excerpt,
            diff=diff,
            stage=failed.stage if failed else None,
            failing_tests=failed.failing_tests if failed else [],
            excerpt=failed.excerpt if failed else "",
            signatures=signatures,
            approaches=approaches,
            trigger=trigger,
            from_model=state.model_key if state else "",
        )

    async def approaches(self, task: Task, state: RunState) -> list[str]:
        log_text = run_log(state.messages)
        if not log_text:
            return []
        messages = [
            {"role": "system", "content": "Rules:\n" + load("shared") + "\n\n" + load("approaches")},
            {"role": "user", "content": f"Task: {task.title}\n\nLog of the previous attempt:\n{log_text}"},
        ]
        try:
            result, _ = await self.turn.utility_call(
                "small", "handoff", messages, max_tokens=500, schema=None, task_id=task.id
            )
        except RunCancelled:
            raise
        except (NoModelAvailable, LlmError, Exception) as exc:  # best effort: the handoff works without it
            log.info("handoff.approaches_skipped", error_type=type(exc).__name__)
            return []
        return parse_bullets(result.text)

    # ------------------------------------------------------------------ review (E8)
    async def review(
        self, task: Task, active: ActiveRun, required: bool, plan_excerpt: str
    ) -> ReviewResult | None:
        try:
            diff = await self.ws.pending_diff(self.sandbox.container, self.turn.session_id)
        except Exception as exc:
            log.warning("review.diff_failed", error_type=type(exc).__name__)
            return None
        lines = sum(
            1 for ln in diff.splitlines() if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
        )
        d = self.deps.router.defaults
        why = review_reason(
            required=required,
            risk_tags=list(task.risk_tags or []),
            diff_lines=lines,
            task_id=task.id,
            sample_rate=d.review_sample_rate,
            lines_over=d.review_diff_lines_over,
        )
        if why is None:
            return None
        await self.verifier.started(task.id, active.run_id, "review")
        task_text = f"{task.title}\n\n{task.description}\n\n## User request\n{self.turn.text}"
        if task.acceptance:
            task_text += "\n\nAcceptance criteria:\n" + "\n".join(
                f"- {a.get('value') if isinstance(a, dict) else a}" for a in task.acceptance
            )
        from app.agent.prompts import system_prompt

        messages = [
            {"role": "system", "content": system_prompt("reviewer", extra=schema_block(ReviewResult))},
            {"role": "user", "content": review_message(task_text, plan_excerpt, diff)},
        ]
        try:
            _, parsed = await self.turn.utility_call(
                "reviewer", "reviewer", messages, max_tokens=4000, schema=ReviewResult, task_id=task.id
            )
        except RunCancelled:
            raise
        except Exception as exc:
            # A review that cannot run does not block the task; the reason is recorded and shown.
            log.warning("review.failed", error_type=type(exc).__name__)
            await self.verifier.record(
                task.id,
                active.run_id,
                StageResult(
                    "review", "skipped", excerpt=f"The review could not run ({type(exc).__name__}). {why}."
                ),
            )
            return None
        assert isinstance(parsed, ReviewResult)
        status = "failed" if blocking(parsed) or parsed.verdict == "plan_conflict" else "passed"
        await self.verifier.record(
            task.id,
            active.run_id,
            StageResult("review", status, command=f"review ({why})", excerpt=review_excerpt(parsed)),
        )
        return parsed

    # ------------------------------------------------------------------ replan (E3)
    async def replan(self, task: Task, outcome: Outcome, plan_excerpt: str) -> Task:
        brief = TaskBrief(
            title=f"Replan task {task.key}: {task.title}",
            description=(
                "The executor stopped this task because it conflicts with the plan. Read what you need, then return the "
                "updated task as JSON matching the PlanTask schema (keep the same id).\n\n"
                f"Current task:\n{json.dumps(_task_json(task), indent=1)}\n\n"
                f"Executor's reason: {outcome.summary or outcome.reason or 'plan_conflict'}\n\n"
                f"## User request\n{self.turn.text}"
            ),
        )
        parsed = await self.turn.planner_run(brief, PlanTask, task_id=task.id, plan_excerpt=plan_excerpt)
        assert isinstance(parsed, PlanTask)
        return await self.set_task(
            task,
            title=parsed.title[:300] or task.title,
            description=parsed.description,
            type=_task_type(parsed.type),
            acceptance=[a.model_dump() for a in parsed.acceptance],
            files_hint=parsed.files_hint,
            risk_tags=list(parsed.risk_tags),
            hard=parsed.hard,
            est_files=parsed.est_files,
            status="pending",
        )


def _task_type(t: str) -> str:
    return "bugfix" if t == "test" else t


def _task_json(task: Task) -> dict[str, Any]:
    return {
        "id": task.key,
        "title": task.title,
        "description": task.description,
        "type": task.type,
        "files_hint": task.files_hint,
        "acceptance": task.acceptance,
        "risk_tags": task.risk_tags,
        "hard": task.hard,
        "est_files": task.est_files,
    }


def report_summary(report: VerificationReport) -> str:
    return ", ".join(f"{s.stage} {s.status}" for s in report.stages)
