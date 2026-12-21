"""Settings page API (ADR 0044): the auto-approve default for new sessions, and the read-only sandbox, budget and
version figures. Database only: no worker, no sandbox."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.app_settings import DEFAULTS_KEY
from app.core.settings import get_settings
from app.db.models import LlmCall, Project, Run, Setting, User
from app.db.models import Session as SessionRow

pytestmark = pytest.mark.integration


async def _project(db: AsyncSession) -> str:
    user = (await db.execute(select(User))).scalar_one()
    p = Project(owner_id=user.id, name="Shop", source_type="empty", volume_name="ca_ws_set", status="ready")
    db.add(p)
    await db.commit()
    return p.id


async def _new_session(client: httpx.AsyncClient, project_id: str) -> dict[str, object]:
    r = await client.post(f"/api/v1/projects/{project_id}/sessions", json={"text": "add a footer"})
    assert r.status_code == 201, r.text
    session: dict[str, object] = r.json()["session"]
    return session


async def test_read_only_figures_come_from_env_and_the_month_spend(
    auth_client: httpx.AsyncClient, db: AsyncSession
) -> None:
    s = get_settings()
    pid = await _project(db)
    sess = SessionRow(project_id=pid, title="Spend")
    db.add(sess)
    await db.flush()
    run = Run(session_id=sess.id, role="ask", tier="open", model_id="m", endpoint_id="e", kind="ask")
    db.add(run)
    await db.flush()
    now = datetime.now(UTC)
    last_month = now.replace(day=1) - timedelta(days=1)
    for cost, at in (("0.250000", now), ("0.500000", now), ("9.000000", last_month)):
        db.add(
            LlmCall(
                run_id=run.id,
                session_id=sess.id,
                model_id="m",
                endpoint_id="e",
                cost_usd=Decimal(cost),
                created_at=at,
            )
        )
    await db.commit()

    r = await auth_client.get("/api/v1/settings")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["session_defaults"] == {"auto_approve_plans": False}
    assert body["sandbox"] == {
        "image": s.SANDBOX_IMAGE,
        "cpus": s.SANDBOX_CPUS,
        "memory": s.SANDBOX_MEMORY,
        "network": s.SANDBOX_NETWORK,
        "idle_minutes": s.SANDBOX_IDLE_MINUTES,
    }
    budgets = body["budgets"]
    assert Decimal(budgets["task_usd"]) == s.TASK_BUDGET_USD
    assert Decimal(budgets["session_usd"]) == s.SESSION_BUDGET_USD
    assert Decimal(budgets["month_usd"]) == s.MONTHLY_BUDGET_USD
    assert Decimal(budgets["month_spent_usd"]) == Decimal("0.75")  # last month's call does not count
    assert datetime.fromisoformat(budgets["month_start"]) == now.replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    about = body["about"]
    assert about["version"] == "0.1.0" and about["llm_mode"] == "fake"
    assert about["python"].startswith("3.") and about["schema_revision"]


async def test_auto_approve_default_applies_to_new_sessions_only(
    auth_client: httpx.AsyncClient, db: AsyncSession
) -> None:
    pid = await _project(db)
    before = await _new_session(auth_client, pid)
    assert before["auto_approve_plans"] is False

    r = await auth_client.put("/api/v1/settings/session-defaults", json={"auto_approve_plans": True})
    assert r.status_code == 200, r.text
    assert r.json()["session_defaults"] == {"auto_approve_plans": True}
    assert (await auth_client.get("/api/v1/settings")).json()["session_defaults"][
        "auto_approve_plans"
    ] is True
    row = (await db.execute(select(Setting).where(Setting.key == DEFAULTS_KEY))).scalar_one()
    assert row.value == {"auto_approve_plans": True}

    after = await _new_session(auth_client, pid)
    assert after["auto_approve_plans"] is True
    # A session made before the change keeps its own value.
    old = (await auth_client.get(f"/api/v1/sessions/{before['id']}")).json()
    assert old["auto_approve_plans"] is False

    # Turning it off again: saved as an update of the same row.
    r = await auth_client.put("/api/v1/settings/session-defaults", json={"auto_approve_plans": False})
    assert r.json()["session_defaults"] == {"auto_approve_plans": False}
    assert (await _new_session(auth_client, pid))["auto_approve_plans"] is False


async def test_a_stored_value_that_no_longer_fits_falls_back_to_off(
    auth_client: httpx.AsyncClient, db: AsyncSession
) -> None:
    db.add(Setting(key=DEFAULTS_KEY, value={"auto_approve_plans": "sometimes"}))
    await db.commit()
    r = await auth_client.get("/api/v1/settings")
    assert r.status_code == 200, r.text
    assert r.json()["session_defaults"] == {"auto_approve_plans": False}


async def test_bad_input_and_no_sign_in_are_refused(auth_client: httpx.AsyncClient) -> None:
    for body in ({}, {"auto_approve_plans": True, "mode": "build"}):
        r = await auth_client.put("/api/v1/settings/session-defaults", json=body)
        assert r.status_code == 422, r.text
    auth_client.cookies.clear()
    assert (await auth_client.get("/api/v1/settings")).status_code == 401
    r = await auth_client.put("/api/v1/settings/session-defaults", json={"auto_approve_plans": True})
    assert r.status_code == 401
