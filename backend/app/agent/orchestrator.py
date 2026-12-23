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
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.agent.context import TaskBrief, task_message
from app.agent.escalation import (
    CHEAP_ROLE,
    ESCALATE_TO,
    TASK_TIME_LIMIT_S,
    Action,
    FailureFacts,
    TaskHistory,
    after_check_failure,
    apply_judge,
    assess,
    cheaper_first,
    escalate,
    trigger_for,
    when_no_model,
)
from app.agent.handoff import MAX_HISTORY_LINES, build_handoff, diff_stats, parse_bullets, run_log, trim_diff
from app.agent.judge import evidence
from app.agent.logic_check import LogicChecker, LogicResult, LogicState, for_next_run, mark_set_aside
from app.agent.loop import Outcome, OutcomeKind, RunCancelled, RunState
from app.agent.progress import Attempt, Delta, compare, snapshot
from app.agent.prompts import load
from app.agent.review import (
    REVIEW_RISK_TAGS,
    blocking,
    review_excerpt,
    review_feedback,
    review_message,
    review_reason,
)
from app.agent.runner import (
    DEFAULT_CONTEXT_CACHE,
    ActiveRun,
    ExecutorJob,
    RunReport,
    SandboxHandle,
    avoided_endpoints,
)
from app.agent.schemas import AdvisorAdvice, Handoff, JudgeVerdict, PlanTask, ReviewResult, schema_block
from app.agent.taskpack import build_task_pack
from app.agent.tools.runtime import ToolContext, ToolRuntime
from app.agent.verifier import StageResult, VerificationReport, Verifier
from app.core.logging import get_logger
from app.db.models import Escalation, RoutingDecision, Task, Verification
from app.llm.client import LlmError
from app.registry.registry import NoModelAvailable
from app.router.engine import RouteDecision, TaskFeatures, cheap_step, effective_policy
from app.sandbox.workspace import Workspace

if TYPE_CHECKING:
    from app.agent.session_turn import SessionTurn

log = get_logger(__name__)
SAME_FAMILY_REVIEW = "Reviewed by {model}, from the coding model's own model family: no reviewer from another family could run."
NOT_REVIEWED = "the review that replaces the test the logic check set aside could not run."
JUDGE_REQUEST_CHARS = 1500  # the user request shown to the judge (ADR 0012); small models get a short prompt
ADVISOR_MAX_TOKENS = 2000  # ADR 0013: a fix plan, not code


def family(model_key: str) -> str:
    """The model family, from the registry key: minimax-m3.1-flash -> minimax, kimi-k3.1-pro -> kimi (ADR 0013)."""
    return model_key.split("-", 1)[0]


@dataclass
class TaskOutcome:
    status: str  # passed, failed, blocked, cancelled
    outcome: Outcome
    stopped: bool = False  # Stop (plan 5.4): offer Retry with the rescue model / Skip / Stop
    reason: str = ""
    summary: str = ""
    tests: dict[str, Any] | None = None
    tried: list[str] = field(default_factory=list)


@dataclass
class FailureLog:
    """Failed checks of one task, all runs together (ADR 0012). Reset when the task is replanned."""

    attempts: list[Attempt] = field(default_factory=list)
    deltas: list[Delta] = field(default_factory=list)
    env_fixes: int = 0
    judge_calls: int = 0

    def lines(self) -> list[str]:
        """One line per failed check, for the handoff to the next model."""
        out = []
        for i, (a, d) in enumerate(zip(self.attempts, self.deltas, strict=True), start=1):
            error = (
                " / ".join(ln for ln in a.core.split("\n") if ln.startswith(("exception ", "frame ")))
                .replace("exception ", "")
                .replace("frame ", "at ")
            )
            bad = f"{a.bad} failing" if a.bad is not None else "failed"
            out.append(f"{i}. {a.stage}: {bad}; {d.describe()}; {error or 'see output'}")
        return out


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
            refresh=sandbox.refresh_verify,  # ADR 0050
        )
        self.logic = LogicChecker(  # ADR 0016
            settings=turn.deps.router.defaults.logic_check,
            manager=sandbox.manager,
            container=sandbox.container,
            root=sandbox.root,
            cfg=sandbox.verify,
            verifier=self.verifier,
            utility_call=turn.utility_call,
        )
        self.open_run: ActiveRun | None = None  # the task's run that is not closed yet (run_task)
        self.task_clock = time.monotonic()  # when run_task started the task in this turn
        self.waited_from = turn.waited_s  # ADR 0053: time waiting for the user is not the task's own time
        self.review_note = ""  # ADR 0052: set by review() when it had to run on the coding model's own family

    # ------------------------------------------------------------------ routing
    async def route_features(self, task: Task) -> TaskFeatures:
        profile = self.deps.client.registry.active_profile(self.turn.profile)
        return features_of(
            task,
            self.turn.mode,
            effective_policy(self.turn.policy, profile),
            list(self.turn.settings.get("languages") or []),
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
            todo=(task.est_files or 1) >= 3,  # ADR 0013: a to-do list only adds steps on small tasks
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
        """Run the task to its end. A Stop or an error outside the executor loop (a check, the review, a replan)
        closes the open run and the task before it goes up: they no longer stay "running" in the transcript.
        A worker shutdown (CancelledError) leaves them open on purpose: Resume continues them."""
        self.open_run = None
        self.task_clock = (
            time.monotonic()
        )  # the time limit counts this turn's work, not a Retry's earlier one
        self.waited_from = self.turn.waited_s
        try:
            return await self._run_task(
                task, decision, plan_excerpt=plan_excerpt, handoff=handoff, trigger=trigger
            )
        except Exception as exc:
            stopped = isinstance(exc, RunCancelled)
            if stopped:
                outcome = Outcome(OutcomeKind.CANCELLED)
            else:
                reason = f"internal error: {type(exc).__name__}"
                outcome = Outcome(OutcomeKind.ERROR, reason=reason, error_code="internal")
            try:
                if self.open_run is not None:
                    await self.open_run.close(outcome)
                await self.set_task(
                    task, status="cancelled" if stopped else "failed", ended_at=datetime.now(UTC)
                )
            except Exception:
                log.warning("task.close_failed", task_id=task.id)
            raise

    async def _run_task(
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
        failures = FailureLog()
        role, budget = decision.role, decision.budget
        rule_id, reason, review_required = decision.rule_id, decision.reason, decision.review == "required"
        pending: Action | None = (
            Action("rescue", trigger, role, "retry with the rescue model") if trigger else None
        )
        from_run: str | None = None
        from_model = ""
        tried: list[str] = []
        avoid: list[str] = []  # models an E7 switch left; later runs of this task do not get them again
        last_outcome = Outcome(OutcomeKind.ERROR, error_code="internal")
        last_tests: dict[str, Any] | None = None
        task = await self.set_task(task, status="running", started_at=task.started_at or datetime.now(UTC))
        d = self.deps.router.defaults
        advice = ""  # the advisor's fix plan for the next run (ADR 0013)
        advise_first = decision.mode == "advise_then_open" and pending is None
        logic_state = LogicState()  # ADR 0016: the task's contract and the cases the logic check confirmed
        cheap = cheap_step(await self.route_features(task), d)  # ADR 0028: small task, hybrid policy
        baseline: dict[str, tuple[str, str]] | None = None  # ADR 0051: the worktree when the task began

        while True:
            if advise_first:
                # ADR 0013 (F2): the frontier model writes the approach in one call; the open executor does the work
                # and the frontier reviewer checks the diff. No advisor answer: the frontier executor works, with the
                # rule's own review setting, as before ADR 0013.
                advise_first = False
                history.advised = True
                advice = await self.advise(task, None, plan_excerpt) or ""
                if not advice:
                    role, budget = ESCALATE_TO, self.deps.router.budget_for(ESCALATE_TO)
                    reason = f"{reason}; the advisor did not answer, so the frontier executor works"
                    review_required = False
            job = ExecutorJob(
                session_id=self.turn.session_id,
                project_id=self.turn.project_id,
                task_id=task.id,
                role=role,
                task=replace(self.brief(task), advice=advice),
                budget=budget,
                plan_excerpt=plan_excerpt,
                handoff=handoff,
                profile=self.turn.profile,
                rule_id=rule_id,
                reason=reason,
                avoid_models=tuple(avoid),
            )
            active = await self.turn.start(job, self.sandbox)
            nxt = (
                when_no_model(pending, role, history, cheap=cheap) if isinstance(active, RunReport) else None
            )
            if nxt is not None:
                # No usable model for this role (rate limits, an outage, no key; ADR 0028): the next step of the
                # ladder, open -> cheap (small tasks) -> frontier, with the handoff already built.
                pending = nxt
                role = nxt.role or ESCALATE_TO
                history.cheap_tried = history.cheap_tried or role == CHEAP_ROLE
                budget = self.deps.router.budget_for(role)
                rule_id, reason = nxt.trigger, f"{nxt.trigger}: {nxt.reason}"
                continue
            if isinstance(active, RunReport):
                task = await self.set_task(task, status="failed", ended_at=datetime.now(UTC))
                return TaskOutcome("failed", active.outcome, reason=active.outcome.reason or "", tried=tried)
            self.open_run = active
            runtime = active.deps.runtime if active.deps is not None else None
            if runtime is not None:
                # ADR 0051: the done check counts this task's own changes, not what earlier tasks left.
                if baseline is None:
                    baseline = await self.task_baseline(runtime)
                runtime.baseline = baseline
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
                if outcome.kind == OutcomeKind.ERROR and outcome.error_code == "model_unavailable":
                    # The run's pinned model stopped answering (all its endpoints failed, e.g. out of credits): the
                    # client parked them, so a new run on the same role gets the next model (E7, FR-R4).
                    action = escalate("E7", role, history, detail=outcome.reason or "")
                    break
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
                logic: LogicResult | None = None
                if report.passed:
                    # ADR 0016: an independent model tries to break the change before the review.
                    logic = await self.logic_check(
                        task,
                        active,
                        report,
                        logic_state,
                        review_required,
                        dispute=outcome.finish.dispute if outcome.finish is not None else "",
                    )
                if logic is not None and logic.status == "violation" and logic.stage is not None:
                    # A confirmed failing case counts like a failing check: the progress rules decide.
                    report = VerificationReport([*report.stages, logic.stage])
                    signature, feedback, failed_stage = logic.signature, logic.feedback, logic.stage
                elif logic is not None:
                    review = await self.review(
                        task,
                        active,
                        review_required,
                        plan_excerpt,
                        forced=logic.review_reason,
                        context=logic.review_context,
                        avoid=logic.review_avoid,
                    )
                    if review is None or not (blocking(review) or review.verdict == "plan_conflict"):
                        await active.close(outcome)
                        checkpoint = await self.ws.checkpoint(
                            self.sandbox.container, self.turn.session_id, f"agent: {task.title}"[:200]
                        )
                        summary = outcome.summary or active.state.final_text
                        if logic.note:
                            summary = f"{summary}\n\n{logic.note}".strip()
                        if review is None and logic.review_context:
                            # ADR 0052: say so when the review that replaces a set-aside test did not happen.
                            summary = f"{summary}\nNot reviewed: {NOT_REVIEWED}".strip()
                        elif review is not None and logic.review_context and self.review_note:
                            summary = f"{summary}\n{self.review_note}".strip()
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
                if is_review:
                    action = after_check_failure(
                        signature, seen, attempts, budget.max_attempts, role, review=True
                    )
                else:
                    action = await self.assess_failure(
                        task, active, report, failures, attempts, budget.max_attempts, role
                    )
                seen.add(signature)
                if action.kind == "reflect":
                    if action.trigger == "ENV":
                        failures.env_fixes += 1
                    elif failures.deltas and failures.deltas[-1].verdict == "progress" and not is_review:
                        feedback = (
                            f"Progress since the last check: {action.reason}. Keep going.\n\n{feedback}"
                        )
                    attempts += 1
                    task = await self.set_task(task, status="running", attempts=task.attempts + 1)
                    # An environment retry says what to do, and still shows the output it is about (ADR 0050).
                    note = f"{action.feedback}\n\n{feedback}" if action.feedback else feedback
                    if active.state.context_tokens > d.fresh_retry_tokens:
                        # ADR 0013 (L3): a long conversation would be paid for again on every retry step.
                        log.info(
                            "task.fresh_retry", task_id=task.id, context_tokens=active.state.context_tokens
                        )
                        active.restart(await self.repair_note(note, failures))
                    else:
                        active.append_user(note)
                    continue
                break

            # Leave this run.
            closed = await active.close(last_outcome)
            assert action is not None
            # ADR 0013: restart, advise; ADR 0028: the cheap executor for small tasks
            action = cheaper_first(action, role, history, advisor=d.advisor, cheap=cheap)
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
                cheap = cheap_step(await self.route_features(task), d)
                role, budget, rule_id, reason = (
                    decision.role,
                    decision.budget,
                    decision.rule_id,
                    decision.reason,
                )
                review_required = decision.review == "required"
                handoff = None
                advice = ""
                advise_first = decision.mode == "advise_then_open"
                seen.clear()
                failures = FailureLog()
                logic_state = LogicState()
                continue
            if action.kind == "restart":
                history.restarts += 1
            elif action.kind == "advise":
                history.advised = True
            if action.kind == "switch":
                history.switches += 1
                avoid.append(from_model)
            else:
                role = action.role or ESCALATE_TO
                history.cheap_tried = history.cheap_tried or role == CHEAP_ROLE
                budget = self.deps.router.budget_for(role)
                rule_id, reason = action.trigger, f"{action.trigger}: {action.reason}"
            pending = action
            task = await self.set_task(task, status="escalated")
            handoff = await self.handoff(
                task,
                closed.state,
                failed_stage,
                sorted(seen),
                action.trigger,
                plan_excerpt,
                attempt_history=failures.lines(),
                # ADR 0052: the logic check's feedback (its test, the checker's reason, how to object) goes to the
                # next model too; the output excerpt alone does not show the test or say how to object.
                feedback=(
                    for_next_run(feedback)
                    if failed_stage is not None and failed_stage.stage == "logic"
                    else ""
                ),
            )
            advice = ""
            if action.kind == "advise":
                advice = await self.advise(task, handoff, plan_excerpt) or ""
                if not advice:
                    # No advisor answer: escalate to the frontier executor, as before ADR 0013.
                    reason_text = action.reason.split("; first a fix plan")[0]
                    pending = Action("escalate", action.trigger, ESCALATE_TO, reason_text)
                    role, budget = ESCALATE_TO, self.deps.router.budget_for(ESCALATE_TO)
                    rule_id, reason = pending.trigger, f"{pending.trigger}: {pending.reason}"
                elif d.lateral_before_frontier:
                    # ADR 0013 (F6): the advised retry runs on another open model family when one is available.
                    avoid.extend(m for m in await self.same_family(from_model, role, avoid) if m not in avoid)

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
        *,
        attempt_history: list[str] | None = None,
        feedback: str = "",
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
            attempt_history=attempt_history,
            feedback=feedback,
        )

    # ------------------------------------------------------------------ failed checks (ADR 0012)
    async def assess_failure(
        self,
        task: Task,
        active: ActiveRun,
        report: VerificationReport,
        failures: FailureLog,
        run_attempts: int,
        max_attempts: int,
        role: str,
    ) -> Action:
        """Rules first; the judge only when the rules are unsure; then the limits again. Records the attempt."""
        try:
            diff = await self.ws.pending_diff(self.sandbox.container, self.turn.session_id)
        except Exception as exc:  # the diff only feeds the "code changed" signal
            log.warning("assess.diff_failed", error_type=type(exc).__name__)
            diff = ""
        attempt = snapshot(report, diff)
        delta = compare(failures.attempts, attempt)
        # From this turn's start of the task: task.started_at is the first attempt's, so after a Retry or Resume (an
        # hour later, say) the 30-minute limit fired at the first failed check.
        # ADR 0053: minus the time spent waiting for the user's answer or approval.
        elapsed = time.monotonic() - self.task_clock - (self.turn.waited_s - self.waited_from)
        facts = FailureFacts(
            attempt=attempt,
            delta=delta,
            earlier=list(failures.attempts),
            run_attempts=run_attempts,
            max_attempts=max_attempts,
            role=role,
            elapsed_s=elapsed,
            env_fixes=failures.env_fixes,
            judge_calls=failures.judge_calls,
        )
        action = assess(facts)
        verdict: JudgeVerdict | None = None
        if action.kind == "judge":
            failures.judge_calls += 1
            verdict = await self.ask_judge(task, active, failures, attempt, delta, facts)
            action = apply_judge(facts, verdict)
        failures.attempts.append(attempt)
        failures.deltas.append(delta)
        log.info(
            "task.assessment",
            task_id=task.id,
            progress=delta.verdict,
            action=action.kind,
            trigger=action.trigger,
            judge=verdict.action if verdict else None,
        )
        await self.events.emit(
            "task.assessment",
            {
                "task_id": task.id,
                "attempt": len(failures.attempts),
                "stage": attempt.stage,
                "progress": delta.verdict,
                "detail": delta.describe(),
                "environment": attempt.env.describe() if attempt.env else None,
                "action": action.kind,
                "trigger": action.trigger,
                "reason": action.reason,
                "judge": verdict.model_dump() if verdict else None,
            },
        )
        return action

    async def ask_judge(
        self,
        task: Task,
        active: ActiveRun,
        failures: FailureLog,
        attempt: Attempt,
        delta: Delta,
        facts: FailureFacts,
    ) -> JudgeVerdict | None:
        """Stage 2 of ADR 0012: a small model reads the evidence table. Any failure means no advice."""
        from app.agent.prompts import system_prompt

        budget = active.state.budget
        text = evidence(
            task_title=task.title,
            model=active.display_name,
            attempts=[*failures.attempts, attempt],
            deltas=[*failures.deltas, delta],
            run_attempts=facts.run_attempts,
            max_attempts=facts.max_attempts,
            elapsed_min=facts.elapsed_s / 60,
            limit_min=TASK_TIME_LIMIT_S / 60,
            cost_usd=float(active.state.cost_usd),
            budget_usd=float(budget.max_usd),
        )
        messages = [
            {"role": "system", "content": system_prompt("judge", extra=schema_block(JudgeVerdict))},
            {"role": "user", "content": f"{text}\n\n## User request\n{self.turn.text[:JUDGE_REQUEST_CHARS]}"},
        ]
        try:
            _, parsed = await self.turn.utility_call(
                "judge", "judge", messages, max_tokens=600, schema=JudgeVerdict, task_id=task.id
            )
        except RunCancelled:
            raise
        except Exception as exc:  # no judge (no model, timeout, bad output): the rules' fallback applies
            log.info("judge.skipped", error_type=type(exc).__name__)
            return None
        return parsed if isinstance(parsed, JudgeVerdict) else None

    # ------------------------------------------------------------------ cheaper steps (ADR 0013)
    async def advise(self, task: Task, handoff: Handoff | None, plan_excerpt: str) -> str | None:
        """One tool-free advisor call (ADR 0013, M4 and F2): a frontier model reads the task, the project context, the
        task's files and the failed attempt (if any) and writes a fix plan for the open executor. None when no
        advisor model gives a usable answer; the caller then falls back to the frontier executor."""
        from app.agent.prompts import system_prompt

        brief = self.brief(task)
        cache = self.deps.context_cache or DEFAULT_CONTEXT_CACHE
        try:
            context = await cache.get(
                self.sandbox.manager, self.sandbox.container, self.sandbox.root, self.sandbox.verify
            )
        except Exception as exc:  # the advice is still useful without the repo map
            log.info("advisor.context_failed", error_type=type(exc).__name__)
            context = ""
        runtime = ToolRuntime(
            ToolContext(
                manager=self.sandbox.manager,
                container=self.sandbox.container,
                root=self.sandbox.root,
                run_id=f"advisor-{task.id}",
                events=self.events,
                verify=self.sandbox.verify,
                cancel=self.turn.cancel,
                allow_secrets=self.sandbox.allow_secrets,
            ),
            allowed=(),
        )
        pack = await build_task_pack(runtime, brief)
        user = "\n\n".join(p for p in [context, task_message(brief, plan_excerpt, handoff), pack] if p)
        messages = [
            {"role": "system", "content": system_prompt("advisor", extra=schema_block(AdvisorAdvice))},
            {"role": "user", "content": user},
        ]
        try:
            _, parsed = await self.turn.utility_call(
                "advisor",
                "advisor",
                messages,
                max_tokens=ADVISOR_MAX_TOKENS,
                schema=AdvisorAdvice,
                task_id=task.id,
            )
        except RunCancelled:
            raise
        except Exception as exc:  # no model, timeout or bad output: the frontier executor works instead
            log.info("advisor.skipped", error_type=type(exc).__name__)
            return None
        if not isinstance(parsed, AdvisorAdvice):
            return None
        log.info("advisor.advice", task_id=task.id, steps=len(parsed.steps))
        return parsed.render()

    async def same_family(self, model: str, role: str, avoid: list[str]) -> list[str]:
        """`model`'s family in `role`, when a model of another family is available (ADR 0013, F6); else []."""
        reg = self.deps.client.registry
        same = [m for m in reg.bindings(role, self.turn.profile) if family(m) == family(model)]
        try:
            reg.select(
                role,
                self.turn.profile,
                health=await self.deps.client.health.load(),
                exclude=avoided_endpoints(self.deps.client, tuple({*avoid, *same})),
            )
        except NoModelAvailable:
            return []
        return same

    async def repair_note(self, feedback: str, failures: FailureLog) -> str:
        """The single message of a fresh retry (ADR 0013, L3): the check output, the earlier failed checks and the
        changes so far. The edits stay in the files; only the conversation is cleared."""
        try:
            diff = await self.ws.pending_diff(self.sandbox.container, self.turn.session_id)
        except Exception as exc:
            log.warning("repair_note.diff_failed", error_type=type(exc).__name__)
            diff = ""
        parts = [
            "## FRESH RETRY: the earlier conversation of this run was cleared to save tokens. Your edits are still in "
            "the files.",
            feedback,
        ]
        lines = failures.lines()[-MAX_HISTORY_LINES:]
        if lines:
            parts.append("Earlier failed checks (oldest first):\n" + "\n".join(lines))
        if diff:
            small = trim_diff(diff)
            parts.append(
                "Your changes so far:\n"
                + (small or "\n".join(f"{f.path} (+{f.additions} -{f.deletions})" for f in diff_stats(diff)))
            )
        return "\n\n".join(parts)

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
                "small", "handoff", messages, max_tokens=500, schema=None, task_id=task.id, cacheable=True
            )
        except RunCancelled:
            raise
        except (NoModelAvailable, LlmError, Exception) as exc:  # best effort: the handoff works without it
            log.info("handoff.approaches_skipped", error_type=type(exc).__name__)
            return []
        return parse_bullets(result.text)

    async def task_baseline(self, runtime: Any) -> dict[str, tuple[str, str]] | None:
        """The worktree when the task began (ADR 0051). None when it cannot be read: the done check then compares
        with the last checkpoint."""
        try:
            return dict(await runtime.worktree_state())
        except RunCancelled:
            raise
        except Exception as exc:
            log.warning("task.baseline_failed", error_type=type(exc).__name__)
            return None

    # ------------------------------------------------------------------ review (E8)
    async def logic_check(
        self,
        task: Task,
        active: ActiveRun,
        report: VerificationReport,
        state: LogicState,
        review_required: bool,
        *,
        dispute: str = "",
    ) -> LogicResult:
        """ADR 0016. Never fails a task by itself breaking: an error here is recorded and the task goes on.
        `dispute`: the executor's objection to the cases confirmed earlier (ADR 0052)."""
        try:
            diff = await self.ws.pending_diff(self.sandbox.container, self.turn.session_id)
        except Exception as exc:
            log.warning("logic.diff_failed", error_type=type(exc).__name__)
            return mark_set_aside(
                LogicResult("skipped"), state
            )  # ADR 0052: a set-aside case still needs its review
        tests = report.tests or {}
        checks = report_summary(report)
        if tests:
            checks += f"; tests: {tests.get('passed', 0)} passed, {tests.get('failed', 0)} failed"
        risk_tags = list(task.risk_tags or [])
        reg = self.deps.client.registry
        model = active.state.model_key
        role = "checker_deep" if risk_tags or review_required else "checker"
        # Leave out the executor's own model family when the checker role has another one.
        same = [m for m in reg.bindings(role, self.turn.profile) if family(m) == family(model)]
        try:
            return await self.logic.check(
                task_id=task.id,
                run_id=active.run_id,
                task_type=task.type,
                risk_tags=risk_tags,
                request=self.turn.text,
                title=task.title,
                description=task.description or "",
                acceptance=self.brief(task).acceptance,
                checks=checks,
                diff=diff,
                state=state,
                deep=role == "checker_deep",
                exclude=tuple(avoided_endpoints(self.deps.client, (model, *same))),
                earlier=self.turn.earlier_requests,
                dispute=dispute,
                objector=model,
            )
        except RunCancelled:
            raise
        except Exception as exc:
            log.warning("logic.failed", task_id=task.id, error_type=type(exc).__name__)
            await self.verifier.record(
                task.id,
                active.run_id,
                StageResult(
                    "logic", "skipped", excerpt=f"The logic check could not run ({type(exc).__name__})."
                ),
            )
            return mark_set_aside(LogicResult("skipped"), state)

    async def review(
        self,
        task: Task,
        active: ActiveRun,
        required: bool,
        plan_excerpt: str,
        *,
        forced: str = "",
        context: str = "",
        avoid: tuple[str, ...] = (),
    ) -> ReviewResult | None:
        """`context`: what the logic check knows that the reviewer must weigh (ADR 0052: the tests it set aside
        after the coding model's objection). Such a review replaces evidence, so it runs on the frontier reviewer,
        and not on the model family of the run's model or of `avoid` (the models whose objection was upheld) when
        the role has another family. If it has none, the review still runs and `review_note` says so."""
        self.review_note = ""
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
            required=required or bool(forced),
            risk_tags=list(task.risk_tags or []),
            diff_lines=lines,
            task_id=task.id,
            sample_rate=d.review_sample_rate,
            lines_over=d.review_diff_lines_over,
        )
        if why is None:
            return None
        if forced and not required:
            why = forced  # ADR 0016: the logic check had nothing to go on
        await self.verifier.started(task.id, active.run_id, "review")
        task_text = f"{task.title}\n\n{task.description}\n\n## User request\n{self.turn.text}"
        if self.turn.earlier_requests:
            # ADR 0052: a follow-up relies on what the user asked earlier in the session.
            task_text += "\n\n## Earlier requests in this session\n" + self.turn.earlier_requests
        if task.acceptance:
            task_text += "\n\nAcceptance criteria:\n" + "\n".join(
                f"- {a.get('value') if isinstance(a, dict) else a}" for a in task.acceptance
            )
        if context:
            task_text += "\n\n## Logic check\n" + context
        from app.agent.prompts import system_prompt

        # ADR 0013 (F8): required and risky reviews stay on the frontier reviewer; sampled and large-diff reviews
        # (quality control) go to a strong open model.
        risky = bool(REVIEW_RISK_TAGS & set(task.risk_tags or []))
        reviewer = "reviewer" if required or risky or context else "reviewer_lite"
        exclude: tuple[str, ...] = ()
        families: set[str] = set()
        if context:
            model = active.state.model_key
            reg = self.deps.client.registry
            families = {family(m) for m in (model, *avoid) if m}
            same = [m for m in reg.bindings(reviewer, self.turn.profile) if family(m) in families]
            exclude = tuple(avoided_endpoints(self.deps.client, (model, *avoid, *same)))
        messages = [
            {"role": "system", "content": system_prompt(reviewer, extra=schema_block(ReviewResult))},
            {"role": "user", "content": review_message(task_text, plan_excerpt, diff)},
        ]
        try:
            res, parsed = await self.turn.utility_call(
                reviewer,
                "reviewer",
                messages,
                max_tokens=2000,
                schema=ReviewResult,
                task_id=task.id,
                exclude=exclude,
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
        command = f"review ({why})"
        used = str(getattr(res, "model_key", "") or "")
        if families and used and family(used) in families:
            # The registry falls back to an avoided model when the role has no other: say so, do not hide it.
            self.review_note = SAME_FAMILY_REVIEW.format(model=used)
            command += " on the coding model's own model family"
        await self.verifier.record(
            task.id,
            active.run_id,
            StageResult("review", status, command=command, excerpt=review_excerpt(parsed)),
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
