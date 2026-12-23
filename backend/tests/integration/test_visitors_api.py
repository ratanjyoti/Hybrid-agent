"""Visitor accounts through the API (ADR 0047): sign-up, what is admin-only, separate data, and the limits."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import presence
from app.core.redis import get_redis
from app.core.security import create_upload_token
from app.core.settings import get_settings
from app.db.models import Job, LlmCall, Project, Run, User
from app.db.models import Session as SessionRow
from app.llm.budget import BudgetReached, budget_statuses, check_budgets, user_month

pytestmark = pytest.mark.integration

# Who may call what. Everything that is not listed needs the admin account.
NO_SIGN_IN = {"/healthz", "/readyz", "/status", "/auth/login", "/auth/logout", "/auth/signup"} | {
    "/internal/uploads/{project_id}",  # the worker's own token
    "/docs",  # asks for sign-in behind a proxy (ADR 0040)
    "/openapi.json",
}
# Each of these checks that the project or session belongs to the caller.
ANY_USER = {
    "/projects",
    "/approvals/{approval_id}",
    "/plans/{plan_id}/approve",
    "/plans/{plan_id}/reject",
} | {
    *(f"/projects/{p}" for p in ("chat", "upload", "{project_id}")),
    *(f"/projects/{{project_id}}/{p}" for p in ("retry-import", "sessions")),
    "/sessions/{session_id}",
    *(
        f"/sessions/{{session_id}}/{p}"
        for p in ("changes/revert", "file", "merge", "messages", "push", "resume", "stop", "terminal")
    ),
    "/sessions/{session_id}/terminal/stop",
    "/sessions/{session_id}/undo",
}
ANN = {"email": "Ann@Example.com", "password": "a long password"}


@pytest.fixture
def signup_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    env = {
        "SIGNUP_ENABLED": "true",
        "USER_MAX_PROJECTS": "2",
        "USER_MONTHLY_BUDGET_USD": "0.50",
        "UPLOAD_DIR": str(tmp_path),
        "GITHUB_TOKEN": "ghp_the_admins_token",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
async def ann(signup_on: None, client: httpx.AsyncClient) -> httpx.AsyncClient:
    r = await client.post("/api/v1/auth/signup", json=ANN)
    assert r.status_code == 201, r.text
    assert r.json()["email"] == "ann@example.com" and r.json()["is_admin"] is False
    return client


@pytest.fixture
async def admin_http(ann: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    """A second browser, signed in as the admin."""
    async with httpx.AsyncClient(
        transport=ann._transport,
        base_url="http://localhost:3400",
        headers={"Origin": "http://localhost:3400"},
    ) as c:
        body = {"email": "admin@example.com", "password": "correct horse battery staple"}
        r = await c.post("/api/v1/auth/login", json=body)
        assert r.status_code == 200 and r.json()["is_admin"] is True
        yield c


async def _id(db: AsyncSession, email: str) -> str:
    return (await db.execute(select(User.id).where(User.email == email))).scalar_one()


async def _project(db: AsyncSession, email: str, name: str = "P") -> str:
    p = Project(
        owner_id=await _id(db, email), name=name, source_type="empty", volume_name="ca_ws_v", status="ready"
    )
    db.add(p)
    await db.commit()
    return p.id


async def _session(db: AsyncSession, project_id: str) -> str:
    s = SessionRow(project_id=project_id, title="S")
    db.add(s)
    await db.commit()
    return s.id


async def _spend(db: AsyncSession, email: str, project_id: str, session_id: str, usd: str) -> None:
    run = Run(session_id=session_id, role="ask", tier="open", model_id="m", endpoint_id="e", kind="ask")
    db.add(run)
    await db.flush()
    db.add(
        LlmCall(
            run_id=run.id,
            session_id=session_id,
            project_id=project_id,
            user_id=await _id(db, email),
            model_id="m",
            endpoint_id="e",
            cost_usd=Decimal(usd),
        )
    )
    await db.commit()


# ---------------------------------------------------------------------- sign-up
async def test_sign_up_is_off_by_default(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/v1/auth/signup", json=ANN)
    assert r.status_code == 403 and r.json()["error"]["code"] == "signup_disabled"
    status = {
        "signup_enabled": False,
        "worker_online": False,
        "gemini_free_tier": False,
        "claude_models": False,
        "files_kept_days": 0,
    }
    assert (await client.get("/api/v1/status")).json() == status


async def test_sign_up_signs_in_and_checks_its_input(ann: httpx.AsyncClient) -> None:
    assert (await ann.get("/api/v1/auth/me")).json()["email"] == "ann@example.com"
    await ann.post("/api/v1/auth/logout")
    ann.cookies.clear()
    assert (await ann.post("/api/v1/auth/login", json=ANN)).status_code == 200
    again = await ann.post("/api/v1/auth/signup", json={**ANN, "email": " ann@example.com"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "email_taken"
    for bad in ({"password": "short"}, {"email": "nobody"}, {"email": "a b@example.com"}):
        assert (await ann.post("/api/v1/auth/signup", json={**ANN, **bad})).status_code == 422


async def test_sign_up_limits(
    signup_on: None, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def make(i: int) -> int:
        body = {**ANN, "email": f"u{i}@example.com"}
        headers = {"X-Forwarded-For": "203.0.113.9"}
        return (await client.post("/api/v1/auth/signup", json=body, headers=headers)).status_code

    assert [await make(i) for i in range(6)] == [201] * 5 + [429]
    monkeypatch.setenv("MAX_USERS", "6")  # the admin and five more
    get_settings.cache_clear()
    r = await client.post("/api/v1/auth/signup", json=ANN)
    assert r.status_code == 403 and r.json()["error"]["code"] == "signup_full"


async def test_sign_up_on_googles_free_service(
    signup_on: None, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_FREE_TIER", "true")
    get_settings.cache_clear()
    assert (await client.get("/api/v1/status")).json()["gemini_free_tier"] is True

    async def join(country: str, **more: Any) -> tuple[int, str]:
        r = await client.post("/api/v1/auth/signup", json={**ANN, **more}, headers={"CF-IPCountry": country})
        return r.status_code, r.json().get("error", {}).get("code", "")

    assert await join("IN") == (400, "confirmation_needed")
    for country in ("DE", "gb", "CH", "NO"):
        assert await join(country, confirmed=True) == (403, "country_not_supported")
    assert await join("IN", confirmed=True) == (201, "")


# ---------------------------------------------------------------------- admin-only, separate data
async def test_what_belongs_to_the_installation_is_admin_only(
    ann: httpx.AsyncClient, admin_http: httpx.AsyncClient
) -> None:
    calls: list[tuple[str, str, Any]] = [
        ("GET", "/settings/provider-keys", None),
        ("PUT", "/settings/provider-keys/ANTHROPIC_API_KEY", {"value": "sk-ant-not-a-real-key"}),
        ("DELETE", "/settings/provider-keys/ANTHROPIC_API_KEY", None),
        ("PUT", "/settings/session-defaults", {"auto_approve_plans": True}),
        ("PUT", "/routing", {}),
        ("DELETE", "/routing", None),
        ("POST", "/models/refresh", None),
        ("POST", "/models/anything/test", None),
        ("POST", "/models/anything/enabled", {"enabled": False}),
        ("GET", "/evals", None),
        ("GET", "/evals/tasks", None),
        ("POST", "/evals", {}),
    ]
    for method, path, body in calls:
        r = await ann.request(method, f"/api/v1{path}", json=body)
        assert r.status_code == 403 and r.json()["error"]["code"] == "admin_only", (method, path, r.text)
    assert (await admin_http.get("/api/v1/settings/provider-keys")).status_code == 200


def _all_routes(routes: list[Any], prefix: str = "") -> list[tuple[str, Any]]:
    """Every (path, route). FastAPI keeps an included router as one entry, so this walks into them."""
    out: list[tuple[str, Any]] = []
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            out += _all_routes(inner.routes, prefix)
        elif getattr(r, "dependant", None) is not None:
            out.append((str(r.path).removeprefix("/api/v1"), r))
    return out


def test_every_write_route_is_reviewed_for_visitors() -> None:
    """A new route that changes something must be added to a list here, so somebody decides who may call it."""
    from app.api.deps import admin_user, current_user
    from app.main import create_app

    def uses(dep: Any, fn: Any) -> bool:
        return dep.call is fn or any(uses(d, fn) for d in dep.dependencies)

    routes = _all_routes(create_app().routes)
    assert len(routes) > 50, "the walk above no longer finds the routes"
    nobody, everybody = set(), set()
    for path, route in routes:
        if not uses(route.dependant, current_user):
            nobody.add(path)
        elif route.methods - {"GET", "HEAD"} and not uses(route.dependant, admin_user):
            everybody.add(path)
        if path.startswith(("/evals", "/settings/provider-keys", "/routing")) and route.methods != {"GET"}:
            assert uses(route.dependant, admin_user), path
    assert nobody == NO_SIGN_IN
    assert everybody == ANY_USER


async def test_visitors_see_only_their_own_work_and_spending(
    ann: httpx.AsyncClient, admin_http: httpx.AsyncClient, db: AsyncSession
) -> None:
    theirs = await _project(db, "admin@example.com", "Secret plans")
    s_admin = await _session(db, theirs)
    await _spend(db, "admin@example.com", theirs, s_admin, "3.00")
    mine = await _project(db, "ann@example.com", "Mine")
    s_mine = await _session(db, mine)
    await _spend(db, "ann@example.com", mine, s_mine, "0.10")

    for path in (f"/projects/{theirs}", f"/sessions/{s_admin}", f"/sessions/{s_admin}/changes"):
        assert (await ann.get(f"/api/v1{path}")).status_code == 404
    assert [p["name"] for p in (await ann.get("/api/v1/projects")).json()["items"]] == ["Mine"]
    usage = (await ann.get("/api/v1/usage")).json()
    assert Decimal(usage["kpis"]["spend_usd"]) == Decimal("0.10")
    assert [r["session_id"] for r in usage["by_session"]] == [s_mine]
    peek = (await ann.get("/api/v1/usage", params={"session_id": s_admin})).json()
    assert Decimal(peek["kpis"]["spend_usd"]) == 0
    assert Decimal((await admin_http.get("/api/v1/usage")).json()["kpis"]["spend_usd"]) == Decimal("3.10")
    budgets = (await ann.get("/api/v1/settings")).json()["budgets"]
    assert (Decimal(budgets["month_usd"]), Decimal(budgets["month_spent_usd"])) == (
        Decimal("0.50"),
        Decimal("0.10"),
    )


async def test_the_servers_github_token_is_the_admins(
    ann: httpx.AsyncClient, admin_http: httpx.AsyncClient, db: AsyncSession
) -> None:
    assert (await ann.get("/api/v1/auth/me")).json()["has_github_token"] is False
    assert (await admin_http.get("/api/v1/auth/me")).json()["has_github_token"] is True
    sid = await _session(db, await _project(db, "ann@example.com"))
    r = await ann.post(f"/api/v1/sessions/{sid}/push", json={"repo_url": "https://github.com/o/r.git"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "token_required"
    assert await get_redis().llen("rpc:requests") == 0  # the worker was not asked


async def test_push_uses_the_server_token_only_when_the_api_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.sandbox import session_ops

    seen: list[str | None] = []

    class Ws:
        async def checkpoint(self, *_a: Any) -> None: ...
        async def push_branch(self, _c: Any, _s: str, _u: str, _b: str, token: str | None) -> str:
            seen.append(token)
            return "abc"

    class Sb:
        workspace, container, session_id, status = Ws(), None, "s", "idle"

    async def fake_open(_sid: str) -> Sb:
        return Sb()

    monkeypatch.setattr(session_ops, "open_sandbox", fake_open)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_the_admins_token")
    args = {"session_id": "s", "url": "https://github.com/o/r.git", "branch": "b"}
    await session_ops.op_push(args)
    await session_ops.op_push({**args, "server_token": False})
    await session_ops.op_push({**args, "server_token": True})
    assert seen == [None, None, "ghp_the_admins_token"]


# ---------------------------------------------------------------------- limits
async def test_project_and_turn_limits(
    ann: httpx.AsyncClient, admin_http: httpx.AsyncClient, db: AsyncSession
) -> None:
    async def make(c: httpx.AsyncClient, name: str) -> httpx.Response:
        return await c.post("/api/v1/projects", json={"name": name, "source": {"type": "empty"}})

    assert (await ann.post("/api/v1/projects/chat")).status_code == 200  # does not count
    first = await make(ann, "one")
    assert [first.status_code, (await make(ann, "two")).status_code] == [201, 201]
    third = await make(ann, "three")
    assert third.status_code == 409 and third.json()["error"]["code"] == "project_limit"
    zipped = await ann.post("/api/v1/projects/upload", data={"name": "z"}, files={"file": ("a.zip", b"PK")})
    assert zipped.status_code == 409
    assert [(await make(admin_http, f"a{i}")).status_code for i in range(4)] == [201] * 4

    await db.execute(update(Project).values(status="ready"))
    await db.commit()
    pid = first.json()["id"]
    one = await ann.post(f"/api/v1/projects/{pid}/sessions", json={"text": "hello"})
    assert one.status_code == 201, one.text
    two = await ann.post(f"/api/v1/projects/{pid}/sessions", json={"text": "hello again"})
    assert two.status_code == 409 and two.json()["error"]["code"] == "turn_limit"
    await db.execute(update(Job).where(Job.kind == "run_session_turn").values(status="done"))
    await db.commit()
    assert (await ann.post(f"/api/v1/projects/{pid}/sessions", json={"text": "now"})).status_code == 201


async def test_a_visitor_has_so_many_messages_a_day(
    ann: httpx.AsyncClient, admin_http: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("USER_MAX_TURNS_PER_DAY", "2")
    get_settings.cache_clear()

    async def send(c: httpx.AsyncClient, project_id: str) -> tuple[int, str]:
        r = await c.post(f"/api/v1/projects/{project_id}/sessions", json={"text": "hello"})
        await db.execute(update(Job).values(status="done"))
        await db.commit()
        return r.status_code, r.json().get("error", {}).get("code", "")

    pid = await _project(db, "ann@example.com")
    assert [await send(ann, pid) for _ in range(3)] == [(201, ""), (201, ""), (429, "daily_limit")]
    admins = await _project(db, "admin@example.com")
    assert [(await send(admin_http, admins))[0] for _ in range(3)] == [201] * 3
    await db.execute(update(Job).values(created_at=datetime.now(UTC) - timedelta(hours=25)))
    await db.commit()
    assert await send(ann, pid) == (201, "")


async def test_a_visitors_monthly_limit_survives_deleting_the_project(
    ann: httpx.AsyncClient, db: AsyncSession
) -> None:
    pid = await _project(db, "ann@example.com")
    await _spend(db, "ann@example.com", pid, await _session(db, pid), "0.60")
    await db.execute(Project.__table__.delete().where(Project.id == pid))  # type: ignore[attr-defined]
    await db.commit()
    sid = await _session(db, await _project(db, "ann@example.com"))
    with pytest.raises(BudgetReached, match=r"Your monthly limit of \$0.50 is used up"):
        await check_budgets(db, session_id=sid)
    admins = await _session(db, await _project(db, "admin@example.com"))
    assert "user" not in {b.name for b in await budget_statuses(db, session_id=admins)}


async def test_open_only_goes_on_when_a_paid_limit_is_used_up(
    ann: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0054: on the public site with Claude, "Open only" reaches the free models only, so a used-up limit does not
    stop it, and the message for the other policies says so."""
    free = Path(__file__).resolve().parents[2] / "config" / "models.free.yaml"
    for k, v in {
        "LLM_MODE": "live",
        "MODELS_CONFIG": str(free),
        "GEMINI_API_KEY": "g",
        "ANTHROPIC_API_KEY": "a",
    }.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    pid = await _project(db, "ann@example.com")
    sid = await _session(db, pid)
    await _spend(db, "ann@example.com", pid, sid, "0.60")
    with pytest.raises(
        BudgetReached,
        match=r"It starts again next month\. To go on with the free models now, choose Open only\.",
    ):
        await check_budgets(db, session_id=sid)
    await db.execute(update(SessionRow).where(SessionRow.id == sid).values(policy="open_only"))
    await db.commit()
    await check_budgets(db, session_id=sid)  # only free models: nothing to stop
    # A run's step is checked by its own model: a paid run started before the switch stays stopped, a free one goes on.
    with pytest.raises(BudgetReached):
        await check_budgets(db, session_id=sid, model_key="claude-sonnet-5-5")
    await check_budgets(db, session_id=sid, model_key="gemini-3.5-flash-lite")
    await db.execute(update(SessionRow).where(SessionRow.id == sid).values(policy="frontier_only"))
    await db.commit()
    with pytest.raises(BudgetReached):
        await check_budgets(db, session_id=sid)


async def test_the_spend_guard_refuses_paid_calls_and_charges_broken_ones(
    ann: httpx.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0054: the model client's last check before a paid call reads the budgets of the call's run, whatever the
    session's policy says, and a paid call that broke off counts against them."""
    from app.llm.budget import DbSpendGuard
    from app.llm.client import LlmError, LlmRequest
    from app.llm.pricing import Costs
    from app.llm.usage import TokenUsage
    from app.registry.registry import Registry, Selection
    from app.registry.schema import load_registry_file

    free = load_registry_file(Path(__file__).resolve().parents[2] / "config" / "models.free.yaml")
    registry = Registry(file=free, settings=get_settings(), env={"ANTHROPIC_API_KEY": "a"})
    key, model, ep = registry.endpoint("anthropic-sonnet-5-5")
    sonnet = Selection("frontier_executor", "hybrid", key, model, ep)
    pid = await _project(db, "ann@example.com")
    sid = await _session(db, pid)
    run = Run(
        session_id=sid,
        role="frontier_executor",
        tier="frontier",
        model_id=key,
        endpoint_id=ep.id,
        kind="executor",
    )
    db.add(run)
    await db.commit()
    await db.execute(update(SessionRow).where(SessionRow.id == sid).values(policy="open_only"))
    await db.commit()
    guard = DbSpendGuard()
    req = LlmRequest(role="frontier_executor", messages=[], run_key=f"{run.id}:compaction")
    await guard.before_paid_call(req, sonnet)  # nothing spent yet

    usage = TokenUsage(input_uncached=1000, cache_write=100000)
    costs = Costs(Decimal("0.252"), Decimal("0.252"), Decimal("0.252"))
    await guard.lost_spend(req, sonnet, usage, costs)
    await guard.lost_spend(req, sonnet, usage, costs)  # $0.504: the visitor's $0.50 is used up
    row = (await db.execute(select(LlmCall).where(LlmCall.run_id == run.id))).scalars().first()
    assert row is not None and row.status == "aborted" and row.session_id == sid and row.user_id is not None
    owner = row.user_id
    user = next(s for s in await budget_statuses(db, session_id=sid) if s.name == "user")
    assert user.reached and user.spent_usd == Decimal("0.504")

    # The session's policy says "Open only", but this call goes to Sonnet: refused.
    with pytest.raises(LlmError) as info:
        await guard.before_paid_call(req, sonnet)
    assert info.value.code == "budget_reached" and "monthly limit" in info.value.message

    # A call that broke off because its session was being deleted: the run is gone, the owner still pays.
    await db.execute(delete(SessionRow).where(SessionRow.id == sid))
    await db.commit()
    await guard.lost_spend(req, sonnet, usage, costs)
    # populate_existing: the row read above is still in this session's map with its old links.
    found = select(LlmCall).where(LlmCall.user_id == owner).execution_options(populate_existing=True)
    rows = (await db.execute(found)).scalars().all()
    assert len(rows) == 3 and {(r.status, r.run_id, r.session_id, r.project_id) for r in rows} == {
        ("aborted", None, None, pid)
    }
    user = await user_month(db, owner, get_settings())
    assert user.spent_usd == Decimal("0.756")


async def test_a_call_is_charged_to_the_projects_owner(ann: httpx.AsyncClient, db: AsyncSession) -> None:
    from app.llm.client import LlmResult
    from app.llm.records import record_call

    pid = await _project(db, "ann@example.com")
    sid = await _session(db, pid)
    run = Run(session_id=sid, role="ask", tier="open", model_id="m", endpoint_id="e", kind="ask")
    db.add(run)
    await db.commit()
    result = LlmResult.__new__(LlmResult)
    from types import SimpleNamespace as NS

    usage = NS(input_uncached=1, cache_read=0, cache_write=0, output=1, reasoning=0)
    costs = NS(cost_usd=Decimal("0.01"), list_cost_usd=Decimal("0.01"), ref_cost_usd=Decimal("0.01"))
    fields = {
        "role": "ask", "tier": "open", "model_key": "m", "endpoint_id": "e", "usage": usage, "costs": costs,
        "latency_ms": 1, "ttft_ms": 1, "cached": False,
    }  # fmt: skip
    for k, v in fields.items():
        object.__setattr__(result, k, v)
    row = await record_call(db, result, run_id=run.id, session_id=sid, project_id=pid)
    await db.refresh(row)
    assert row.user_id == await _id(db, "ann@example.com")


# ---------------------------------------------------------------------- the worker's side
async def test_the_worker_fetches_uploads_with_its_token(ann: httpx.AsyncClient) -> None:
    pid = "01JZZZZZZZZZZZZZZZZZZZZZZZ"
    url = f"/api/v1/internal/uploads/{pid}"
    assert (await ann.get(url)).status_code == 401  # being signed in is not enough
    good = {"Authorization": f"Bearer {create_upload_token(get_settings(), pid)}"}
    assert (await ann.get(url, headers=good)).status_code == 404
    (get_settings().UPLOAD_DIR / f"{pid}.zip").write_bytes(b"PK-zip")
    r = await ann.get(url, headers=good)
    assert r.status_code == 200 and r.content == b"PK-zip"
    assert (await ann.get("/api/v1/internal/uploads/..%2f..%2fetc", headers=good)).status_code in {404, 422}


async def test_status_shows_whether_the_worker_is_there(ann: httpx.AsyncClient) -> None:
    ann.cookies.clear()
    status = {
        "signup_enabled": True,
        "worker_online": False,
        "gemini_free_tier": False,
        "claude_models": False,
        "files_kept_days": 0,
    }
    assert (await ann.get("/api/v1/status")).json() == status
    await presence.beat(get_redis())
    assert (await ann.get("/api/v1/status")).json()["worker_online"] is True
    assert 0 < await get_redis().ttl(presence.KEY) <= presence.TTL_S


# ---------------------------------------------------------------------- the worker inside the API (ADR 0048)
async def _until(check: Any, what: str) -> None:
    for _ in range(100):
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"never happened: {what}")


@pytest.fixture
def worker_in_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from app.sandbox import manager

    class NoSandbox:  # what a worker asks of it by itself
        async def cleanup(self, *_a: Any, **_kw: Any) -> list[str]:
            return []

        def __getattr__(self, name: str) -> Any:
            return self.cleanup

    monkeypatch.setattr(manager, "_manager", NoSandbox())
    monkeypatch.setenv("WORKER_IN_API", "true")
    monkeypatch.setenv("WORKER_POLL_S", "0.1")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


async def test_the_api_can_run_the_worker_itself(
    worker_in_api: None, admin: object, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.main import create_app
    from app.workers import main as worker

    done: list[str] = []

    async def handler(job: Any) -> None:
        done.append(job.id)

    monkeypatch.setitem(worker.HANDLERS, "health_check", handler)
    app = create_app()
    async with app.router.lifespan_context(app):
        await _until(lambda: presence.worker_online(get_redis()), "the worker says it is there")
        job = Job(kind="health_check", payload={})
        db.add(job)
        await db.commit()

        async def finished() -> bool:
            await db.refresh(job)
            return job.status == "done"

        await _until(finished, "the job is done")
        assert done == [job.id]
    names = {t.get_name() for t in asyncio.all_tasks() if t is not asyncio.current_task()}
    left = [t for t in asyncio.all_tasks() if "workers/main.py" in str(t.get_coro())]
    assert not left, names  # leaving the API stops the worker too


async def test_the_api_stops_when_its_worker_dies(
    worker_in_api: None, admin: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host then starts both again. A site whose agent never answers would stay broken."""
    import os
    import signal

    from app.main import create_app
    from app.workers import main as worker

    async def broken(_stop: Any) -> None:
        raise RuntimeError("no database")

    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(worker, "run_worker", broken)
    monkeypatch.setattr("app.main.os.kill", lambda pid, sig: signals.append((pid, sig)))
    app = create_app()
    async with app.router.lifespan_context(app):

        async def told() -> bool:
            return bool(signals)

        await _until(told, "the server is told to stop")
    assert signals == [(os.getpid(), signal.SIGTERM)]
