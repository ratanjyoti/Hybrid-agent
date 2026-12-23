"""One executor run end to end: pick the model, create the run, build the message layout, loop, close the run.

The orchestrator (M5 session turns, M7 tasks, verification and escalation) calls `run_executor` once per run.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.agent.context import PREFIX_PARTS, ProjectContextCache, TaskBrief, build_messages, task_message
from app.agent.loop import LoopDeps, Outcome, OutcomeKind, RunState, executor_loop
from app.agent.schemas import Handoff
from app.agent.store import DbRunStore
from app.agent.taskpack import build_task_pack, focus_files
from app.agent.tools.runtime import ApprovalHook, AskUserHook, ToolContext, ToolResult, ToolRuntime
from app.agent.tools.specs import EXECUTOR_ROLES, tool_names, tools_for
from app.core.logging import get_logger
from app.events.writer import EventSink
from app.llm.client import ModelClient
from app.registry.registry import NoModelAvailable
from app.registry.schema import Budget, Endpoint, ModelSpec, RoutingDefaults, cache_mode
from app.sandbox.detect import STAGES, VerifyConfig
from app.sandbox.manager import SandboxManager
from app.sandbox.workspace import worktree_verify

log = get_logger(__name__)

_CONTEXT_CACHE = ProjectContextCache()
DEFAULT_CONTEXT_CACHE = _CONTEXT_CACHE  # also read by the advisor call (ADR 0013)
# ADR 0014: the planner keeps its newest 5 tool results whole (executors keep `mask_keep_results`, 3): it reads to
# compare files, and it writes notes before older results are hidden.
PLANNER_KEEP_RESULTS = 5


@dataclass
class ExecutorJob:
    session_id: str
    project_id: str
    task_id: str | None
    role: str
    task: TaskBrief
    budget: Budget
    plan_excerpt: str = ""
    handoff: Handoff | None = None
    profile: str | None = None
    kind: str = "executor"
    rule_id: str | None = None
    reason: str | None = None
    # Models this run must not use: ones that already failed this task (E7 switch) or this planning step. The 5-minute
    # unhealthy mark alone is not enough: a slow failure can outlast it, and a model that sent bad tool calls is healthy.
    avoid_models: tuple[str, ...] = ()


def avoided_endpoints(client: ModelClient, models: tuple[str, ...]) -> list[str]:
    """Endpoint ids of `models` (unknown keys are ignored), for the registry's `exclude`."""
    out: list[str] = []
    for key in models:
        try:
            out.extend(ep.id for ep in client.registry.model(key).endpoints)
        except KeyError:
            continue
    return out


@dataclass
class SandboxHandle:
    manager: SandboxManager
    container: Any
    root: str
    verify: VerifyConfig
    allow_secrets: bool = False
    # The project's own check commands (its settings page): they win over detection (plan 5.10).
    verify_override: dict[str, Any] | None = None
    # False when the project had no .agent/agent.yaml at import: one in the worktree was written in a session, and
    # may add checks but not replace the ones its files give (ADR 0050).
    own_yaml: bool = True

    async def refresh_verify(self) -> bool:
        """Detect the checks again from the worktree as it is now, and add what is new to `verify`, in place (ADR 0050).

        The verifier, the logic check and the tools share that object, so all of them see the new checks. The checks
        only grow: the agent's own edits cannot remove or replace one. True if they changed. On an error the checks
        stay as they were."""
        try:
            fresh = await worktree_verify(
                self.manager,
                self.container,
                self.root,
                self.verify,
                self.verify_override,
                own_yaml=self.own_yaml,
            )
        except Exception as exc:
            log.warning("verify.redetect_failed", error_type=type(exc).__name__, error=str(exc)[:300])
            return False
        changed = self.verify.update_from(fresh)
        if changed:
            stages = [s for s in STAGES if getattr(self.verify, s)]
            log.info("verify.redetected", source=self.verify.source, stages=stages)
        return changed


@dataclass
class RunReport:
    run_id: str | None
    outcome: Outcome
    state: RunState | None


class ActiveRun:
    """One open run: loop it, append a message (E1 reflect: same run, same model), loop again, close it."""

    def __init__(
        self,
        job: ExecutorJob,
        run_id: str,
        state: RunState,
        deps: LoopDeps | None,
        store: DbRunStore,
        events: EventSink,
        display_name: str,
    ) -> None:
        self.job, self.run_id, self.state, self.deps = job, run_id, state, deps
        self.store, self.events, self.display_name = store, events, display_name
        self.closed = False

    async def loop(self) -> Outcome:
        assert self.deps is not None
        try:
            return await executor_loop(self.state, self.deps)
        except Exception as exc:
            log.exception("run.failed", run_id=self.run_id)
            await self.events.emit(
                "error",
                {
                    "code": "internal",
                    "message": "The run failed with an internal error.",
                    "retryable": True,
                    "run_id": self.run_id,
                },
            )
            return Outcome(
                OutcomeKind.ERROR, reason=f"internal error: {type(exc).__name__}", error_code="internal"
            )

    def append_user(self, text: str) -> None:
        self.state.messages.append({"role": "user", "content": text})
        self.state.nudged = False

    def restart(self, note: str) -> None:
        """Fresh retry (ADR 0013, L3): keep the prefix (system, project context, task) and replace the conversation
        with one short note, so a retry no longer pays for the whole earlier conversation on every step."""
        self.state.messages = [*self.state.messages[:PREFIX_PARTS], {"role": "user", "content": note}]
        self.state.nudged = False
        self.state.compacted = False
        self.state.context_tokens = self.state.estimator.messages(
            self.state.messages, self.state.tools or None
        )

    async def close(self, outcome: Outcome) -> RunReport:
        if not self.closed:
            self.closed = True
            await self.store.finish_run(self.state, outcome)
            await self.events.emit(
                "run.completed",
                {
                    "run_id": self.run_id,
                    "role": self.job.role,
                    "tier": self.state.tier,
                    "model_id": self.state.model_key,
                    "task_id": self.job.task_id,
                    "outcome": outcome.kind.value,
                    "reason": outcome.reason,
                    "summary": outcome.summary or self.state.final_text,
                    "steps": self.state.steps,
                    "cost_usd": self.state.cost_usd if self.state.cost_usd else Decimal(0),
                },
            )
        return RunReport(self.run_id, outcome, self.state)


def run_budget(job_budget: Budget, kind: str, tier: str, defaults: RoutingDefaults) -> Budget:
    """The budget a run gets once its model is known (ADR 0023).

    Frontier budgets assume a frontier model that caches its prompt. When an open model fills a frontier role (the
    open_only profile, or no frontier key), every step resends the whole conversation uncached, and 150k input tokens
    end the run after about 15 steps. Such an executor gets at least the open executor's token budget, which ADR 0015
    sized for uncached open models. The cost cap is unchanged.
    """
    open_tokens = defaults.open_budget.max_input_tokens
    if (
        kind != "executor"
        or tier != "open"
        or not open_tokens
        or not job_budget.max_input_tokens
        or job_budget.max_input_tokens >= open_tokens
    ):
        return job_budget
    return job_budget.model_copy(update={"max_input_tokens": open_tokens})


def wants_slim_context(kind: str, work_role: str, model: ModelSpec, endpoint: Endpoint) -> bool:
    """ADR 0045: an executor run on an endpoint that caches nothing drops the README and repo map after its first
    change. Planner, ask and check runs, and endpoints that cache, keep the whole context."""
    return kind == "executor" and work_role in EXECUTOR_ROLES and cache_mode(model, endpoint) == "none"


async def start_run(
    job: ExecutorJob,
    sandbox: SandboxHandle,
    *,
    client: ModelClient,
    events: EventSink,
    store: DbRunStore,
    cancel: asyncio.Event,
    defaults: RoutingDefaults,
    approve: ApprovalHook | None = None,
    context_cache: ProjectContextCache | None = None,
    system_extra: str = "",
    ask_user: AskUserHook | None = None,
) -> ActiveRun | RunReport:
    """Pick the model, create the run, build the message layout. A RunReport means no model was available.

    `ask_user`: the hook for the executor's question to the user (ADR 0053); given, the executor roles get the tool."""
    try:
        selection = client.registry.select(
            job.role,
            job.profile,
            health=await client.health.load(),
            exclude=avoided_endpoints(client, job.avoid_models),
        )
    except NoModelAvailable:
        code, message = client.registry.none_left(job.role, job.profile)
        if job.avoid_models and code != "models_busy":
            message = f"No other model is available for the {job.role} role ({', '.join(job.avoid_models)} already failed)."
        await events.emit("error", {"code": code, "message": message, "retryable": code == "models_busy"})
        return RunReport(None, Outcome(OutcomeKind.ERROR, reason=message, error_code=code), None)

    run = await store.create_run(
        session_id=job.session_id,
        task_id=job.task_id,
        role=job.role,
        selection=selection,
        kind=job.kind,
        handoff=job.handoff.model_dump() if job.handoff else None,
        rule_id=job.rule_id,
        reason=job.reason,
    )
    await events.emit(
        "run.started",
        {
            "run_id": run.id,
            "role": job.role,
            "tier": selection.model.tier,
            "model_id": selection.model_key,
            "display_name": selection.model.display_name,
            "endpoint_id": selection.endpoint.id,
            "task_id": job.task_id,
            "kind": job.kind,
            "warning": selection.warning,
            "rule_id": job.rule_id,
            "reason": job.reason,
        },
    )
    # The role picks the model. A task executed by another role (R3 sends docs tasks to `small`) still gets the
    # executor's prompt and tools (ADR 0007).
    work_role = job.role if job.kind != "executor" or job.role in EXECUTOR_ROLES else "open_executor"
    ask = ask_user if job.kind == "executor" and work_role in EXECUTOR_ROLES else None
    state = RunState(
        run_id=run.id,
        session_id=job.session_id,
        project_id=job.project_id,
        task_id=job.task_id,
        role=job.role,
        model_key=selection.model_key,
        tier=selection.model.tier,
        effective_window=selection.model.effective_window,
        budget=run_budget(job.budget, job.kind, selection.model.tier, defaults),
        messages=[],
        tools=tools_for(work_role, ask_user=ask is not None, todo=job.task.todo),
        profile=job.profile,
        stream_text=job.kind != "planner",
        caches=cache_mode(selection.model, selection.endpoint) != "none",
        # ADR 0014: the planner's old reads are hidden too (it keeps more of them and writes notes), and near its
        # budget it is asked for the plan instead of being stopped with none.
        mask_keep=PLANNER_KEEP_RESULTS if job.kind == "planner" else None,
        wrap_up=job.kind == "planner",
        slim_context=wants_slim_context(job.kind, work_role, selection.model, selection.endpoint),
    )
    active = ActiveRun(job, run.id, state, None, store, events, selection.model.display_name)
    try:

        async def on_result(step: int, result: ToolResult) -> None:
            await store.record_tool(run.id, step, result)

        runtime = ToolRuntime(
            ToolContext(
                manager=sandbox.manager,
                container=sandbox.container,
                root=sandbox.root,
                run_id=run.id,
                events=events,
                verify=sandbox.verify,
                cancel=cancel,
                allow_secrets=sandbox.allow_secrets,
                approve=approve,
                ask_user=ask,
                priority_files=list(job.task.files_hint),
                on_result=on_result,
                refresh_verify=sandbox.refresh_verify,
            ),
            allowed=tool_names(work_role, ask_user=ask is not None, todo=job.task.todo),
        )
        focus: list[str] = []
        if job.kind == "planner":
            # ADR 0014: the planner's repo map (and its repo_map tool) lists the files that match the request first.
            focus = await focus_files(runtime, job.task)
            runtime.ctx.priority_files = focus
        cache = context_cache or _CONTEXT_CACHE
        project_context = await cache.get(
            sandbox.manager, sandbox.container, sandbox.root, sandbox.verify, priority=focus
        )
        text = task_message(job.task, job.plan_excerpt, job.handoff)
        state.messages = build_messages(work_role, project_context, text, system_extra=system_extra)
        if job.kind in {"executor", "planner"} and work_role != "ask":
            # ADR 0013: the task's files are loaded by code, not by read steps.
            pack = await build_task_pack(runtime, job.task, located=focus or None)
            if pack:
                state.messages.append({"role": "user", "content": pack})
        active.deps = LoopDeps(client, runtime, events, store, cancel, defaults)
    except Exception as exc:
        log.exception("run.start_failed", run_id=run.id)
        await events.emit(
            "error",
            {
                "code": "internal",
                "message": "The run failed with an internal error.",
                "retryable": True,
                "run_id": run.id,
            },
        )
        return await active.close(
            Outcome(OutcomeKind.ERROR, reason=f"internal error: {type(exc).__name__}", error_code="internal")
        )
    return active


async def run_executor(
    job: ExecutorJob,
    sandbox: SandboxHandle,
    *,
    client: ModelClient,
    events: EventSink,
    store: DbRunStore,
    cancel: asyncio.Event,
    defaults: RoutingDefaults,
    approve: ApprovalHook | None = None,
    context_cache: ProjectContextCache | None = None,
) -> RunReport:
    """Start a run, loop it once, close it."""
    active = await start_run(
        job,
        sandbox,
        client=client,
        events=events,
        store=store,
        cancel=cancel,
        defaults=defaults,
        approve=approve,
        context_cache=context_cache,
    )
    if isinstance(active, RunReport):
        return active
    return await active.close(await active.loop())
