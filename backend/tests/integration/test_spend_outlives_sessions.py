"""Deleting a session or project keeps its model calls (QA pages-config-01, ADR 0042).

Before, the delete cascaded into llm_calls: Usage lost the calls and the month's budget went down, so deleting sessions
made room for more spending. Database only: no sandbox, no worker.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.db.models import LlmCall, Project, Run, User
from app.db.models import Session as SessionRow
from app.llm.budget import budget_statuses
from tests.conftest import BACKEND_DIR

pytestmark = pytest.mark.integration

PREVIOUS = "7c1e2b9d0a10"  # the revision before 0003_llm_calls_outlive_sessions


async def _seed(db: AsyncSession, owner_id: str, name: str = "Spend") -> tuple[str, str]:
    """A project with one session, one run and two paid calls of 0.25 each (1,200 tokens each)."""
    project = Project(owner_id=owner_id, name=name, source_type="empty", volume_name=f"ca-{name.lower()}")
    db.add(project)
    await db.flush()
    session = SessionRow(project_id=project.id, title="Paid work", mode="build", policy="auto")
    db.add(session)
    await db.flush()
    run = Run(
        session_id=session.id,
        role="frontier_executor",
        tier="frontier",
        model_id="claude-test",
        endpoint_id="anthropic/claude-test",
        kind="executor",
    )
    db.add(run)
    await db.flush()
    for _ in range(2):
        # A plain insert names only these columns, so it also works on the old schema (the migration test below).
        await db.execute(
            insert(LlmCall.__table__).values(  # type: ignore[arg-type]
                id=new_id(),
                run_id=run.id,
                session_id=session.id,
                project_id=project.id,
                role="frontier_executor",
                tier="frontier",
                model_id="claude-test",
                endpoint_id="anthropic/claude-test",
                input_uncached=1000,
                output_tokens=200,
                cost_usd=Decimal("0.25"),
                ref_cost_usd=Decimal("0.25"),
            )
        )
    await db.commit()
    return project.id, session.id


async def _month_spent(db: AsyncSession) -> Decimal:
    month = [s for s in await budget_statuses(db) if s.name == "month"]
    return month[0].spent_usd


async def _usage(client: httpx.AsyncClient, **params: str) -> dict[str, Any]:
    r = await client.get("/api/v1/usage", params=params)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


def _figures(u: dict[str, Any]) -> tuple[Decimal, int, int, list[tuple[str, int, Decimal]]]:
    k = u["kpis"]
    models = [(m["model_id"], m["calls"], Decimal(m["cost_usd"])) for m in u["by_model"]]
    return Decimal(k["spend_usd"]), k["calls"], k["tokens"], models


async def test_deleting_a_session_leaves_the_months_spend(
    auth_client: httpx.AsyncClient, db: AsyncSession, admin: User
) -> None:
    project_id, session_id = await _seed(db, admin.id)
    before = await _usage(auth_client)
    assert _figures(before) == (Decimal("0.5"), 2, 2400, [("claude-test", 2, Decimal("0.5"))])
    assert [s["session_id"] for s in before["by_session"]] == [session_id]
    assert await _month_spent(db) == Decimal("0.5")

    assert (await auth_client.delete(f"/api/v1/sessions/{session_id}")).status_code == 204

    db.expire_all()
    rows = list((await db.execute(select(LlmCall))).scalars())
    assert [(r.run_id, r.session_id, r.project_id) for r in rows] == [(None, None, project_id)] * 2
    assert await _month_spent(db) == Decimal("0.5")  # the budget does not get room back
    after = await _usage(auth_client)
    assert _figures(after) == _figures(before)  # totals, tokens (the run join) and models
    assert after["by_day"] == before["by_day"] and after["by_role"] == before["by_role"]
    assert after["by_session"] == []  # the session is gone; its calls have no row of their own
    assert _figures(await _usage(auth_client, project_id=project_id))[0] == Decimal("0.5")


async def test_deleting_a_project_leaves_the_months_spend(
    auth_client: httpx.AsyncClient, db: AsyncSession, admin: User
) -> None:
    await _seed(db, admin.id, "Kept")
    project_id, _ = await _seed(db, admin.id, "Gone")
    assert await _month_spent(db) == Decimal("1.0")

    r = await auth_client.delete(f"/api/v1/projects/{project_id}", params={"confirm": "Gone"})
    assert r.status_code == 204, r.text

    db.expire_all()
    assert await db.get(Project, project_id) is None
    assert (
        await db.execute(select(Run).join(SessionRow).where(SessionRow.project_id == project_id))
    ).all() == []
    assert len((await db.execute(select(LlmCall))).scalars().all()) == 4
    assert await _month_spent(db) == Decimal("1.0")
    assert _figures(await _usage(auth_client))[:3] == (Decimal("1.0"), 4, 4800)


async def _alembic(*args: str) -> None:
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=dict(os.environ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


async def _delete_rules(db: AsyncSession) -> dict[str, str]:
    rows = await db.execute(
        text(
            "SELECT conname, confdeltype::text FROM pg_constraint "
            "WHERE conrelid = 'llm_calls'::regclass AND contype = 'f'"
        )
    )
    rules = {str(name): str(rule) for name, rule in rows.all()}
    await db.commit()  # hold no lock while alembic alters the table
    return rules


async def test_the_migration_keeps_existing_rows(db: AsyncSession, admin: User) -> None:
    """Upgrade on a database that already has calls: the rows stay as they were, and only the delete rule changes."""
    keep_rows = {"fk_llm_calls_run_id_runs": "n", "fk_llm_calls_session_id_sessions": "n"}  # n = SET NULL
    now = {**keep_rows, "fk_llm_calls_user_id_users": "n"}  # added later (ADR 0047)
    assert await _delete_rules(db) == now
    try:
        await _alembic("downgrade", PREVIOUS)
        assert await _delete_rules(db) == dict.fromkeys(keep_rows, "c")  # c = CASCADE, as before
        _, session_id = await _seed(db, admin.id)
        await _alembic("upgrade", "head")
    finally:
        await _alembic("upgrade", "head")  # never leave the test database on the old schema

    assert await _delete_rules(db) == now
    assert len((await db.execute(select(LlmCall).where(LlmCall.session_id == session_id))).all()) == 2
    await db.execute(delete(SessionRow).where(SessionRow.id == session_id))
    await db.commit()
    rows = list((await db.execute(select(LlmCall))).scalars())
    assert [(r.run_id, r.session_id, r.cost_usd) for r in rows] == [(None, None, Decimal("0.25"))] * 2
    assert {r.user_id for r in rows} == {admin.id}  # filled in for the calls that were already there
