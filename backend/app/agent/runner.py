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
from app.agent.tools.specs import tool_names, tools_for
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
        },
    )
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
        tools=tools_for(job.role),
        profile=job.profile,
    )
    try:
        cache = context_cache or _CONTEXT_CACHE
        project_context = await cache.get(sandbox.manager, sandbox.container, sandbox.root, sandbox.verify)
        state.messages = build_messages(
            job.role, project_context, task_message(job.task, job.plan_excerpt, job.handoff)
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
            allowed=tool_names(job.role),
        )
        outcome = await executor_loop(state, LoopDeps(client, runtime, events, store, cancel, defaults))
    except Exception as exc:
        log.exception("run.failed", run_id=run.id)
        outcome = Outcome(
            OutcomeKind.ERROR, reason=f"internal error: {type(exc).__name__}", error_code="internal"
        )
        await events.emit(
            "error",
            {
                "code": "internal",
                "message": "The run failed with an internal error.",
                "retryable": True,
                "run_id": run.id,
            },
        )
    await store.finish_run(state, outcome)
    await events.emit(
        "run.completed",
        {
            "run_id": run.id,
            "role": job.role,
            "tier": state.tier,
            "model_id": state.model_key,
            "task_id": job.task_id,
            "outcome": outcome.kind.value,
            "reason": outcome.reason,
            "summary": outcome.summary or state.final_text,
            "steps": state.steps,
            "cost_usd": state.cost_usd if state.cost_usd else Decimal(0),
        },
    )
    return RunReport(run.id, outcome, state)
