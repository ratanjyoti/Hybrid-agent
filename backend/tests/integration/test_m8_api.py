"""M8 API: usage aggregates (checked against SQL), models statuses, routing settings, General chat project."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Escalation, LlmCall, Project, Run, Task, User
from app.db.models import Session as SessionRow

pytestmark = pytest.mark.integration


async def _seed(db: AsyncSession) -> dict[str, str]:
    """Two sessions in one project; calls on three tiers over two days; tasks passed, failed and escalated."""
    user = (await db.execute(select(User))).scalar_one()
    p = Project(owner_id=user.id, name="Shop", source_type="empty", volume_name="ca_ws_x", status="ready")
    other = Project(
        owner_id=user.id, name="Other", source_type="empty", volume_name="ca_ws_y", status="ready"
    )
    db.add_all([p, other])
    await db.flush()
    s1 = SessionRow(project_id=p.id, title="Add cart")
    s2 = SessionRow(project_id=other.id, title="Fix login")
    db.add_all([s1, s2])
    await db.flush()
    t1 = Task(session_id=s1.id, seq=1, title="cart", type="feature", status="passed")
    t2 = Task(session_id=s1.id, seq=2, title="tests", type="test", status="failed")
    t3 = Task(session_id=s2.id, seq=1, title="login", type="bugfix", status="passed")
    db.add_all([t1, t2, t3])
    await db.flush()
    db.add(Escalation(task_id=t2.id, trigger="E2", from_model="fake-open", to_model="fake-frontier"))
    db.add(Escalation(task_id=t2.id, trigger="STOP", from_model="fake-frontier"))
    now = datetime.now(UTC)
    rows = [
        # session, tier, model, cost, ref, in, cache_read, out, days ago
        (s1, "open", "deepseek-v4.1-flash", "0.010000", "0.200000", 1000, 3000, 200, 0),
        (s1, "frontier", "claude-sonnet-5-5", "0.300000", "0.500000", 2000, 0, 300, 0),
        (s1, "small", "glm-5.3-flash", "0.000000", "0.010000", 100, 0, 10, 1),
        (s2, "open", "deepseek-v4.1-flash", "0.020000", "0.300000", 500, 500, 100, 1),
    ]
    for sess, tier, model, cost, ref, inp, cached, out, ago in rows:
        run = Run(
            session_id=sess.id,
            role="open_executor",
            tier=tier,
            model_id=model,
            endpoint_id="e",
            kind="executor",
        )
        db.add(run)
        await db.flush()
        db.add(
            LlmCall(
                run_id=run.id,
                session_id=sess.id,
                project_id=sess.project_id,
                role="open_executor" if tier != "small" else "small",
                tier=tier,
                model_id=model,
                endpoint_id="e",
                input_uncached=inp,
                cache_read=cached,
                output_tokens=out,
                cost_usd=Decimal(cost),
                ref_cost_usd=Decimal(ref),
                created_at=now - timedelta(days=ago),
            )
        )
    await db.commit()
    return {"project": p.id, "s1": s1.id, "s2": s2.id}


async def test_usage_matches_sql(auth_client: httpx.AsyncClient, db: AsyncSession) -> None:
    ids = await _seed(db)
    r = await auth_client.get("/api/v1/usage")
    assert r.status_code == 200, r.text
    u: dict[str, Any] = r.json()
    total = (await db.execute(select(func.sum(LlmCall.cost_usd)))).scalar_one()
    ref = (await db.execute(select(func.sum(LlmCall.ref_cost_usd)))).scalar_one()
    k = u["kpis"]
    assert Decimal(k["spend_usd"]) == total == Decimal("0.33")
    assert Decimal(k["est_frontier_cost_usd"]) == ref
    assert Decimal(k["est_saving_usd"]) == ref - total
    assert k["calls"] == 4 and k["tasks"] == 3 and k["resolved_tasks"] == 2
    assert Decimal(k["cost_per_resolved_task_usd"]) == Decimal("0.165")
    assert k["escalated_tasks"] == 1 and k["escalation_rate"] == pytest.approx(1 / 3)
    assert k["cache_hit_rate"] == pytest.approx(3500 / (3500 + 3600))
    assert sum(Decimal(d["total_usd"]) for d in u["by_day"]) == total
    assert sum(Decimal(m["cost_usd"]) for m in u["by_model"]) == total
    assert len(u["by_day"]) == 2
    today = u["by_day"][-1]
    assert Decimal(today["frontier_usd"]) == Decimal("0.3") and Decimal(today["open_usd"]) == Decimal("0.01")
    # ADR 0036: tokens and calls per day and tier, so free open-model work shows on the chart too.
    assert (today["open_tokens"], today["frontier_tokens"], today["small_tokens"]) == (4200, 2300, 0)
    assert today["tokens"] == 6500 and (today["open_calls"], today["frontier_calls"], today["calls"]) == (
        1,
        1,
        2,
    )
    assert sum(d["tokens"] for d in u["by_day"]) == k["tokens"] and sum(d["calls"] for d in u["by_day"]) == 4
    top = u["by_model"][0]
    assert top["model_id"] == "claude-sonnet-5-5" and top["display_name"] == "Claude Sonnet 5.5"
    sessions = {s["session_id"]: s for s in u["by_session"]}
    assert sessions[ids["s1"]]["tasks_passed"] == 1 and sessions[ids["s1"]]["escalations"] == 1
    assert Decimal(sessions[ids["s1"]]["cost_usd"]) == Decimal("0.31")

    # Filters: project and session.
    r = await auth_client.get("/api/v1/usage", params={"project_id": ids["project"]})
    assert Decimal(r.json()["kpis"]["spend_usd"]) == Decimal("0.31") and r.json()["kpis"]["tasks"] == 2
    r = await auth_client.get("/api/v1/usage", params={"session_id": ids["s2"]})
    assert Decimal(r.json()["kpis"]["spend_usd"]) == Decimal("0.02")
    assert [x["role"] for x in r.json()["by_role"]] == ["open_executor"]
    # Window: yesterday only.
    y = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    r = await auth_client.get("/api/v1/usage", params={"from": y, "to": y})
    assert Decimal(r.json()["kpis"]["spend_usd"]) == Decimal("0.02")
    r = await auth_client.get("/api/v1/usage", params={"from": "2026-02-01", "to": "2026-01-01"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_range"


async def test_models_statuses(auth_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NVIDIA_API_KEY", "test-key")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app.core.settings import get_settings

    monkeypatch.setattr(get_settings(), "LLM_MODE", "live")
    r = await auth_client.get("/api/v1/models")
    assert r.status_code == 200, r.text
    models = {m["key"]: m for m in r.json()["models"]}
    assert "fake-open" not in models
    assert models["claude-opus-5-5"]["status"] == "no_key"
    assert models["claude-opus-5-5"]["endpoint_in_use"] is None
    nim = models["glm-5.3-flash"]
    assert nim["status"] == "trial_only" and nim["endpoints"][0]["in_use"]
    assert Decimal(nim["endpoints"][0]["test_cost_usd"]) >= 0
    assert "planner" in models["claude-opus-5-5"]["roles"]

    # Disable the NIM endpoint: status "disabled"; enable again.
    eid = nim["endpoints"][0]["id"]
    r = await auth_client.post(f"/api/v1/models/{eid}/enabled", json={"enabled": False})
    m = {x["key"]: x for x in r.json()["models"]}["glm-5.3-flash"]
    assert m["endpoints"][0]["status"] == "disabled" and not m["endpoints"][0]["enabled"]
    r = await auth_client.post(f"/api/v1/models/{eid}/enabled", json={"enabled": True})
    assert {x["key"]: x for x in r.json()["models"]}["glm-5.3-flash"]["status"] == "trial_only"
    assert (await auth_client.post("/api/v1/models/nope/enabled", json={"enabled": True})).status_code == 404


async def test_models_fake_mode_and_test_connection(auth_client: httpx.AsyncClient) -> None:
    r = await auth_client.get("/api/v1/models")
    body = r.json()
    assert body["llm_mode"] == "fake" and body["profile"] == "fake"
    keys = {m["key"] for m in body["models"]}
    assert {"fake-open", "fake-frontier", "fake-small"} <= keys and "claude-opus-5-5" not in keys
    t = await auth_client.post("/api/v1/models/fake-open/test")
    assert t.status_code == 200, t.text
    assert t.json()["ok"] is True and Decimal(t.json()["cost_usd"]) < Decimal("0.001")
    assert (await auth_client.post("/api/v1/models/nope/test")).status_code == 404


async def test_routing_settings_roundtrip(auth_client: httpx.AsyncClient, db: AsyncSession) -> None:
    r = await auth_client.get("/api/v1/routing")
    base = r.json()
    assert base["profile"] == "hybrid" and not base["customised"]
    assert base["bindings"]["hybrid"]["planner"][0] == "claude-sonnet-5-5"  # ADR 0013: Opus is planner_deep
    body = {
        k: base[k] for k in ("profile", "bindings", "defaults", "confidential_mode", "allow_trial_endpoints")
    }
    body["profile"] = "open_only"
    body["bindings"]["hybrid"]["planner"] = ["gpt-5.5", "claude-opus-5-5"]
    body["defaults"]["review_sample_rate"] = 0.25
    r = await auth_client.put("/api/v1/routing", json=body)
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["customised"] and saved["profile"] == "open_only"
    assert saved["bindings"]["hybrid"]["planner"] == ["gpt-5.5", "claude-opus-5-5"]
    assert saved["bindings"]["hybrid"]["reviewer"] == base["bindings"]["hybrid"]["reviewer"]
    assert saved["defaults"]["review_sample_rate"] == 0.25

    # The overrides reach routing: registry bindings and router defaults.
    from app.registry.overrides import load_overrides
    from app.registry.registry import get_registry
    from app.router.engine import get_router

    o = await load_overrides(db)
    assert o is not None and o.profile == "open_only"
    assert o.bindings == {"hybrid": {"planner": ["gpt-5.5", "claude-opus-5-5"]}}  # only the differences
    reg = get_registry().with_overrides(o)
    assert reg.default_profile == "open_only"
    from app.registry.overrides import effective_bindings

    assert effective_bindings(reg.file, o, "hybrid")["planner"] == ["gpt-5.5", "claude-opus-5-5"]
    assert get_router().with_overrides(o).defaults.review_sample_rate == 0.25

    bad = {**body, "bindings": {"hybrid": {"planner": ["no-such-model"]}}}
    r = await auth_client.put("/api/v1/routing", json=bad)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_routing"
    bad = {**body, "bindings": {"hybrid": {"planner": ["fake-open"]}}}
    assert (await auth_client.put("/api/v1/routing", json=bad)).status_code == 400
    bad = {**body, "defaults": {**body["defaults"], "review_sample_rate": 2}}
    assert (await auth_client.put("/api/v1/routing", json=bad)).status_code == 422

    r = await auth_client.delete("/api/v1/routing")
    assert r.status_code == 200 and not r.json()["customised"] and r.json()["profile"] == "hybrid"
    assert await load_overrides(db) is None


async def test_general_chat_project(auth_client: httpx.AsyncClient, db: AsyncSession) -> None:
    """The hidden workspace for sessions with no project (ADR 0008, renamed "No project" by ADR 0038)."""
    missing = await auth_client.get("/api/v1/projects/chat")
    assert missing.status_code == 404  # reading it never creates it
    a = await auth_client.post("/api/v1/projects/chat")
    assert a.status_code == 200, a.text
    assert a.json()["kind"] == "chat" and a.json()["name"] == "No project"
    got = await auth_client.get("/api/v1/projects/chat")
    assert got.status_code == 200 and got.json()["id"] == a.json()["id"]
    b = await auth_client.post("/api/v1/projects/chat")
    assert b.json()["id"] == a.json()["id"]  # one per user
    listed = (await auth_client.get("/api/v1/projects")).json()["items"]
    assert all(p["id"] != a.json()["id"] for p in listed)  # hidden from project lists
    assert (await auth_client.get(f"/api/v1/projects/{a.json()['id']}")).json()["kind"] == "chat"
    row = await db.get(Project, a.json()["id"])
    assert row is not None and row.settings["template"] == "blank"
    # One made before ADR 0038 is still called "General chat": reading it gives it the new name.
    row.name = "General chat"
    await db.commit()
    renamed = await auth_client.get("/api/v1/projects/chat")
    assert renamed.json()["name"] == "No project"
