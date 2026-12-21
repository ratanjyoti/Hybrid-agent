"""Persist one row in `llm_calls` per model call (plan section 4.4); cost aggregation reads only this table."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import LlmCall, Project
from app.llm.client import LlmResult


async def record_call(
    db: AsyncSession,
    result: LlmResult,
    *,
    run_id: str,
    session_id: str | None = None,
    project_id: str | None = None,
    commit: bool = True,
) -> LlmCall:
    row = LlmCall(
        run_id=run_id,
        session_id=session_id,
        project_id=project_id,
        # Whose monthly limit it counts against (ADR 0047), looked up in the same INSERT.
        user_id=select(Project.owner_id).where(Project.id == project_id).scalar_subquery()
        if project_id
        else None,
        role=result.role,
        tier=result.tier,
        model_id=result.model_key,
        endpoint_id=result.endpoint_id,
        input_uncached=result.usage.input_uncached,
        cache_read=result.usage.cache_read,
        cache_write=result.usage.cache_write,
        output_tokens=result.usage.output,
        reasoning_tokens=result.usage.reasoning,
        cost_usd=result.costs.cost_usd,
        list_cost_usd=result.costs.list_cost_usd,
        ref_cost_usd=result.costs.ref_cost_usd,
        latency_ms=result.latency_ms,
        ttft_ms=result.ttft_ms,
        status="cached" if result.cached else "ok",
    )
    db.add(row)
    if commit:
        await db.commit()
    return row


async def record_failure(
    db: AsyncSession,
    *,
    run_id: str,
    role: str,
    model_id: str,
    endpoint_id: str,
    error_type: str,
    session_id: str | None = None,
    commit: bool = True,
) -> LlmCall:
    row = LlmCall(
        run_id=run_id,
        session_id=session_id,
        role=role,
        model_id=model_id,
        endpoint_id=endpoint_id,
        cost_usd=Decimal(0),
        status="error",
        error_type=error_type[:64],
    )
    db.add(row)
    if commit:
        await db.commit()
    return row
