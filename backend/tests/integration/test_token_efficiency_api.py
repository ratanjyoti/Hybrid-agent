"""Usage token-efficiency figures (ADR 0010): total tokens, tokens per resolved task, wasted tokens and cache hits."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Escalation, LlmCall, Project, Run, Task, User
from app.db.models import Session as SessionRow

pytestmark = pytest.mark.integration


async def test_wasted_tokens_and_cached_responses(auth_client: httpx.AsyncClient, db: AsyncSession) -> None:
    user = (await db.execute(select(User))).scalar_one()
    p = Project(owner_id=user.id, name="Tokens", source_type="empty", volume_name="ca_ws_t", status="ready")
    db.add(p)
    await db.flush()
    s = SessionRow(project_id=p.id, title="Efficiency")
    db.add(s)
    await db.flush()
    passed = Task(session_id=s.id, seq=1, title="escalated then passed", type="bugfix", status="passed")
    failed = Task(session_id=s.id, seq=2, title="failed", type="bugfix", status="failed")
    db.add_all([passed, failed])
    await db.flush()

    async def run(
        task: Task | None, tier: str, tokens: tuple[int, int, int], cost: str, status: str = "ok"
    ) -> Run:
        r = Run(
            session_id=s.id,
            task_id=task.id if task else None,
            role="x",
            tier=tier,
            model_id="m",
            endpoint_id="e",
            kind="executor",
        )
        db.add(r)
        await db.flush()
        inp, cached, out = tokens
        db.add(
            LlmCall(
                run_id=r.id,
                session_id=s.id,
                project_id=p.id,
                role="x",
                tier=tier,
                model_id="m",
                endpoint_id="e",
                input_uncached=inp,
                cache_read=cached,
                output_tokens=out,
                cost_usd=Decimal(cost),
                status=status,
            )
        )
        return r

    open_try = await run(passed, "open", (1000, 4000, 500), "0.002")  # replaced by the frontier run: wasted
    frontier = await run(passed, "frontier", (2000, 1000, 300), "0.050")
    await run(failed, "open", (700, 0, 100), "0.001")  # failed task: wasted
    await run(None, "small", (0, 0, 0), "0", status="cached")  # intake answered from the cache
    db.add(Escalation(task_id=passed.id, from_run_id=open_try.id, to_run_id=frontier.id, trigger="E2"))
    await db.commit()

    r = await auth_client.get("/api/v1/usage", params={"session_id": s.id})
    assert r.status_code == 200, r.text
    k = r.json()["kpis"]
    assert k["tokens"] == 5500 + 3300 + 800
    assert k["wasted_tokens"] == 5500 + 800
    assert Decimal(k["wasted_cost_usd"]) == Decimal("0.003")
    assert k["wasted_share"] == pytest.approx(6300 / 9600)
    assert k["tokens_per_resolved_task"] == 9600  # one resolved task carries all the tokens, waste included
    assert k["cached_responses"] == 1
