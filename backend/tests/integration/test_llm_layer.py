"""M3 with the database and Redis: budgets, call records, endpoint health, discovery and the token bucket."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.core.settings import Settings, get_settings
from app.db.models import LlmCall, ModelHealth, Project, Run, Task, User
from app.db.models import Session as SessionRow
from app.llm.budget import BudgetReached, budget_statuses, check_budgets
from app.llm.client import DbHealthStore, LlmRequest, ModelClient
from app.llm.fake import FakeModel
from app.llm.ratelimit import RateLimitTimeout, TokenBucket
from app.llm.records import record_call, record_failure
from app.registry.health import DISCOVERY_URLS, discover, load_health, mark_ok, mark_unhealthy
from app.registry.registry import Registry
from app.registry.schema import load_registry_file

pytestmark = pytest.mark.integration

CONFIG = Path(__file__).resolve().parents[2] / "config"
FILE = load_registry_file(CONFIG / "models.yaml")
SCRIPTS = Path(__file__).resolve().parents[2] / "app" / "llm" / "fake_scripts"


async def _session_with_run(db: AsyncSession, run_count: int = 1) -> tuple[SessionRow, Task, list[Run]]:
    user = (await db.execute(select(User))).scalars().first()
    if user is None:
        user = User(email="t@example.com", password_hash="x")
        db.add(user)
        await db.flush()
    project = Project(
        owner_id=user.id, name="p", source_type="empty", volume_name="ca_ws_test", status="ready"
    )
    db.add(project)
    await db.flush()
    sess = SessionRow(project_id=project.id)
    db.add(sess)
    await db.flush()
    task = Task(session_id=sess.id, seq=1, title="t", type="bugfix")
    db.add(task)
    await db.flush()
    runs = []
    for _ in range(run_count):
        run = Run(
            task_id=task.id,
            session_id=sess.id,
            role="open_executor",
            tier="open",
            model_id="fake-open",
            endpoint_id="fake-open",
            kind="executor",
        )
        db.add(run)
        runs.append(run)
    await db.commit()
    return sess, task, runs


def _call(run: Run, sess: SessionRow, cost: str, created: datetime | None = None) -> LlmCall:
    row = LlmCall(
        run_id=run.id,
        session_id=sess.id,
        role="open_executor",
        tier="open",
        model_id="fake-open",
        endpoint_id="fake-open",
        cost_usd=Decimal(cost),
    )
    if created is not None:
        row.created_at = created
    return row


async def test_budgets_run_task_session_month(db: AsyncSession) -> None:
    sess, task, (r1, r2) = await _session_with_run(db, run_count=2)
    db.add_all([_call(r1, sess, "0.10"), _call(r1, sess, "0.06"), _call(r2, sess, "0.50")])
    # last month's spend does not count for this month
    db.add(_call(r2, sess, "100", created=datetime.now(UTC).replace(day=1) - timedelta(days=2)))
    await db.commit()
    settings = Settings(
        TASK_BUDGET_USD=Decimal("5"), SESSION_BUDGET_USD=Decimal("200"), MONTHLY_BUDGET_USD=Decimal("50")
    )
    statuses = {
        s.name: s
        for s in await budget_statuses(
            db,
            run_id=r1.id,
            run_max_usd=Decimal("0.15"),
            task_id=task.id,
            session_id=sess.id,
            settings=settings,
        )
    }
    assert statuses["run"].spent_usd == Decimal("0.16") and statuses["run"].reached
    assert statuses["task"].spent_usd == Decimal("100.66")  # both runs of the task, all time
    assert statuses["session"].spent_usd == Decimal("100.66")
    assert statuses["month"].spent_usd == Decimal("0.66")
    with pytest.raises(BudgetReached) as exc:
        await check_budgets(db, run_id=r1.id, run_max_usd=Decimal("0.15"), settings=settings)
    assert exc.value.status.name == "run" and "routing.yaml" in str(exc.value)
    with pytest.raises(BudgetReached, match="TASK_BUDGET_USD"):
        await check_budgets(db, run_id=r2.id, run_max_usd=Decimal("1000"), task_id=task.id, settings=settings)
    await check_budgets(db, run_id=r2.id, run_max_usd=Decimal("1000"), session_id=sess.id, settings=settings)
    tight = Settings(MONTHLY_BUDGET_USD=Decimal("0.50"))
    with pytest.raises(BudgetReached, match="MONTHLY_BUDGET_USD"):
        await check_budgets(db, settings=tight)


async def test_record_call_from_a_fake_result(db: AsyncSession) -> None:
    sess, _task, (run,) = await _session_with_run(db)
    reg = Registry(file=FILE, settings=Settings(LLM_MODE="fake"), env={})
    client = ModelClient(reg, fake=FakeModel(SCRIPTS))
    msgs = [
        {"role": "system", "content": "You are a coding agent."},
        {"role": "user", "content": "fix the bug"},
    ]
    res = await client.complete(LlmRequest(role="open_executor", messages=msgs))
    row = await record_call(db, res, run_id=run.id, session_id=sess.id, project_id=sess.project_id)
    await record_failure(
        db,
        run_id=run.id,
        session_id=sess.id,
        role="open_executor",
        model_id="fake-open",
        endpoint_id="fake-open",
        error_type="RateLimitError",
    )
    rows = (await db.execute(select(LlmCall).order_by(LlmCall.created_at))).scalars().all()
    assert len(rows) == 2
    assert rows[0].id == row.id and rows[0].status == "ok" and rows[0].endpoint_id == "fake-open"
    assert rows[0].input_uncached == res.usage.input_uncached and rows[0].output_tokens == res.usage.output
    assert rows[0].ref_cost_usd == res.costs.ref_cost_usd > 0
    assert rows[1].status == "error" and rows[1].cost_usd == 0


async def test_health_mark_load_and_expiry(db: AsyncSession) -> None:
    past = datetime.now(UTC) - timedelta(minutes=10)
    await mark_unhealthy(db, "nim-glm-5.3-flash", "RateLimitError")
    await mark_unhealthy(db, "deepinfra-glm-5.3", "AuthenticationError", now=past)
    await mark_ok(db, "anthropic-opus-5-5", latency_ms=900)
    health = await load_health(db)
    now = datetime.now(UTC)
    assert health["nim-glm-5.3-flash"].blocks(now)
    assert not health["deepinfra-glm-5.3"].blocks(now)  # the 5 minutes are over
    assert not health["anthropic-opus-5-5"].blocks(now)
    row = await db.get(ModelHealth, "anthropic-opus-5-5")
    assert row is not None and row.p50_latency_ms == 900 and row.last_ok_at is not None
    # mark_ok clears an earlier unhealthy mark
    await mark_ok(db, "nim-glm-5.3-flash")
    assert not (await load_health(db))["nim-glm-5.3-flash"].blocks(now)


async def test_db_health_store_drives_selection(db_clean: None) -> None:
    store = DbHealthStore()
    await store.unhealthy("nim-glm-5.3-flash", "server error")
    reg = Registry(
        file=FILE, settings=Settings(LLM_MODE="live"), env={"NVIDIA_API_KEY": "x", "DEEPINFRA_API_KEY": "x"}
    )
    sel = reg.select("intake", health=await store.load())
    assert sel.endpoint.id == "deepinfra-glm-5.3-flash"
    assert ("nim-glm-5.3-flash", "marked unhealthy") in sel.skipped


@respx.mock
async def test_discovery_marks_missing_models(db: AsyncSession) -> None:
    reg = Registry(file=FILE, settings=Settings(LLM_MODE="live"), env={"NVIDIA_API_KEY": "nvapi-x"})
    nim_ids = [
        "z-ai/glm-5.3-flash",
        "moonshotai/kimi-k3.1-pro",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3-ultra-550b-a55b",
    ]  # minimax-m3.1-flash left out on purpose
    route = respx.get(DISCOVERY_URLS["nvidia_nim"]).mock(
        return_value=httpx.Response(200, json={"object": "list", "data": [{"id": i} for i in nim_ids]})
    )
    result = await discover(db, reg)
    assert route.call_count == 1
    assert route.calls[0].request.headers["Authorization"] == "Bearer nvapi-x"
    assert result.checked["nim-glm-5.3-flash"] == "ok"
    assert result.checked["nim-minimax-m3.1-flash"] == "missing"
    assert not any(
        eid.startswith(("deepinfra-", "openrouter-")) for eid in result.checked
    )  # no key: not checked
    health = await load_health(db)
    assert health["nim-minimax-m3.1-flash"].status == "missing"
    sel = reg.select("open_executor", health=health)
    assert sel.endpoint.id != "nim-minimax-m3.1-flash"


@respx.mock
async def test_discovery_survives_a_provider_error(db: AsyncSession) -> None:
    reg = Registry(file=FILE, settings=Settings(LLM_MODE="live"), env={"NVIDIA_API_KEY": "nvapi-x"})
    respx.get(DISCOVERY_URLS["nvidia_nim"]).mock(return_value=httpx.Response(503))
    result = await discover(db, reg)
    assert result.errors == {"nvidia_nim": "HTTPStatusError"} and result.checked == {}
    assert await load_health(db) == {}


async def test_token_bucket(db_clean: None) -> None:
    bucket = TokenBucket(get_redis())
    # rpm 3: three immediate tokens, then a wait of about 20 s for the next one
    assert [await bucket.try_acquire("ep-a", 3) for _ in range(3)] == [0.0, 0.0, 0.0]
    wait = await bucket.try_acquire("ep-a", 3)
    assert 19.0 < wait <= 20.0
    assert await bucket.try_acquire("ep-b", 3) == 0.0  # buckets are per endpoint
    with pytest.raises(RateLimitTimeout):
        await bucket.acquire("ep-a", 3, timeout_s=1.0)
    fast = TokenBucket(get_redis())
    assert await fast.acquire("ep-c", 6000, timeout_s=1.0) == 0.0


def test_settings_budget_defaults() -> None:
    s = get_settings()
    assert s.MONTHLY_BUDGET_USD > 0 and s.SESSION_BUDGET_USD > 0 and s.TASK_BUDGET_USD > 0
