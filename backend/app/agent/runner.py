"""One executor run end to end: pick the model, create the run, build the message layout, loop, close the run.

The orchestrator (M5 session turns, M7 tasks, verification and escalation) calls `run_executor` once per run.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.agent.context import ProjectContextCache, TaskBrief, build_messages, task_message
from app.agent.loop import LoopDeps, Outcome, OutcomeKind, RunState, executor_loop
from app.agent.schemas import Handoff
from app.agent.store import DbRunStore
from app.agent.tools.runtime import ApprovalHook, ToolContext, ToolResult, ToolRuntime
from app.agent.tools.specs import EXECUTOR_ROLES, tool_names, tools_for
from app.core.logging import get_logger
from app.events.writer import EventSink
from app.llm.client import ModelClient
from app.registry.registry import NoModelAvailable
from app.registry.schema import Budget, RoutingDefaults
from app.sandbox.detect import VerifyConfig
from app.sandbox.manager import SandboxManager

log = get_logger(__name__)

_CONTEXT_CACHE = ProjectContextCache()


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


@dataclass
class SandboxHandle:
    manager: SandboxManager
    container: Any
    root: str
    verify: VerifyConfig
    allow_secrets: bool = False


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
) -> ActiveRun | RunReport:
    """Pick the model, create the run, build the message layout. A RunReport means no model was available."""
    try:
        selection = client.registry.select(job.role, job.profile, health=await client.health.load())
    except NoModelAvailable:
        message = (
            f"No model is available for the {job.role} role. Add an API key in .env (see the Models page)."
        )
        await events.emit("error", {"code": "no_model_available", "message": message, "retryable": False})
        return RunReport(
            None, Outcome(OutcomeKind.ERROR, reason=message, error_code="no_model_available"), None
        )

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
    state = RunState(
        run_id=run.id,
        session_id=job.session_id,
        project_id=job.project_id,
        task_id=job.task_id,
        role=job.role,
        model_key=selection.model_key,
        tier=selection.model.tier,
        effective_window=selection.model.effective_window,
        budget=job.budget,
        messages=[],
        tools=tools_for(work_role),
        profile=job.profile,
        stream_text=job.kind != "planner",
    )
    active = ActiveRun(job, run.id, state, None, store, events, selection.model.display_name)
    try:
        cache = context_cache or _CONTEXT_CACHE
        project_context = await cache.get(sandbox.manager, sandbox.container, sandbox.root, sandbox.verify)
        state.messages = build_messages(
            work_role,
            project_context,
            task_message(job.task, job.plan_excerpt, job.handoff),
            system_extra=system_extra,
        )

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
                priority_files=list(job.task.files_hint),
                on_result=on_result,
            ),
            allowed=tool_names(work_role),
        )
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
