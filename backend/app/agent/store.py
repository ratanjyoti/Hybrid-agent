"""Persistence for runs (plan 4.4): runs, llm_calls, tool_calls, assistant messages, cost totals, budgets."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.loop import Outcome, OutcomeKind, RunState
from app.agent.tools.runtime import ToolResult, redact_args
from app.db.models import Message, Run, Task
from app.db.models import Session as SessionRow
from app.db.models import ToolCall as ToolCallRow
from app.llm.budget import BudgetReached, check_budgets
from app.llm.client import LlmResult
from app.llm.records import record_call
from app.registry.health import mark_unhealthy
from app.registry.registry import Selection

OUTPUT_EXCERPT_CHARS = 20_000

RUN_STATUS = {
    OutcomeKind.FINISHED: "completed",
    OutcomeKind.BLOCKED: "completed",
    OutcomeKind.CANCELLED: "cancelled",
}


class DbRunStore:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession] | None = None) -> None:
        if sessionmaker is None:
            from app.db.session import get_sessionmaker

            sessionmaker = get_sessionmaker()
        self.sessionmaker = sessionmaker

    async def create_run(
        self,
        *,
        session_id: str,
        task_id: str | None,
        role: str,
        selection: Selection,
        kind: str,
        handoff: dict[str, Any] | None = None,
        rule_id: str | None = None,
        reason: str | None = None,
    ) -> Run:
        async with self.sessionmaker() as db:
            run = Run(
                session_id=session_id,
                task_id=task_id,
                role=role,
                tier=selection.model.tier,
                model_id=selection.model_key,
                endpoint_id=selection.endpoint.id,
                kind=kind,
                status="running",
                handoff_in=handoff,
                rule_id=rule_id,
                reason=reason,
            )
            db.add(run)
            await db.commit()
            return run

    async def finish_run(self, state: RunState, outcome: Outcome) -> None:
        async with self.sessionmaker() as db:
            await db.execute(
                update(Run)
                .where(Run.id == state.run_id)
                .values(
                    status=RUN_STATUS.get(outcome.kind, "failed"),
                    outcome=outcome.kind.value,
                    steps=state.steps,
                    ended_at=datetime.now(UTC),
                )
            )
            await db.commit()

    async def record_call(self, state: RunState, result: LlmResult) -> tuple[Decimal, Decimal]:
        async with self.sessionmaker() as db:
            await record_call(
                db,
                result,
                run_id=state.run_id,
                session_id=state.session_id,
                project_id=state.project_id,
                commit=False,
            )
            await db.execute(
                update(Run)
                .where(Run.id == state.run_id)
                .values(cost_usd=Run.cost_usd + result.costs.cost_usd, steps=state.steps)
            )
            if state.task_id:
                await db.execute(
                    update(Task)
                    .where(Task.id == state.task_id)
                    .values(cost_usd=Task.cost_usd + result.costs.cost_usd)
                )
            row = (
                await db.execute(
                    update(SessionRow)
                    .where(SessionRow.id == state.session_id)
                    .values(
                        cost_usd=SessionRow.cost_usd + result.costs.cost_usd,
                        est_frontier_cost_usd=SessionRow.est_frontier_cost_usd + result.costs.ref_cost_usd,
                    )
                    .returning(SessionRow.cost_usd, SessionRow.est_frontier_cost_usd)
                )
            ).one()
            await db.commit()
            return Decimal(row[0]), Decimal(row[1])

    async def add_assistant_message(self, state: RunState, message_id: str, text: str) -> None:
        async with self.sessionmaker() as db:
            db.add(
                Message(
                    id=message_id,
                    session_id=state.session_id,
                    role="assistant",
                    content={
                        "text": text,
                        "run_id": state.run_id,
                        "model_id": state.model_key,
                        "role": state.role,
                    },
                )
            )
            await db.commit()

    async def check_budgets(self, state: RunState) -> BudgetReached | None:
        async with self.sessionmaker() as db:
            try:
                await check_budgets(
                    db, task_id=state.task_id, session_id=state.session_id, model_key=state.model_key
                )
            except BudgetReached as exc:
                return exc
        return None

    async def mark_unhealthy(self, endpoint_id: str, reason: str) -> None:
        async with self.sessionmaker() as db:
            await mark_unhealthy(db, endpoint_id, reason)

    async def record_tool(self, run_id: str, step: int, result: ToolResult) -> None:
        async with self.sessionmaker() as db:
            db.add(
                ToolCallRow(
                    run_id=run_id,
                    step=step,
                    call_id=result.call_id[:100],
                    tool=result.name[:32],
                    args=redact_args(result.args or {}),
                    status=result.status,
                    exit_code=result.exit_code,
                    output_excerpt=result.content[:OUTPUT_EXCERPT_CHARS],
                    duration_ms=result.duration_ms,
                )
            )
            await db.commit()
