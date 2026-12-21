"""M1 integration tests: auth, CSRF, error format, pagination, projects API, OpenAPI."""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.integration

LOGIN = {"email": "admin@example.com", "password": "correct horse battery staple"}


async def test_changing_admin_email_renames_the_admin_and_locks_other_accounts(db: object) -> None:
    """QA 2026-12-13: a new ADMIN_EMAIL created a second user; the old email and password still signed in, and the new
    admin saw none of the old projects."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.bootstrap import ensure_admin
    from app.core.security import hash_password, verify_password
    from app.core.settings import get_settings
    from app.db.models import Project, User

    assert isinstance(db, AsyncSession)
    first = await ensure_admin(db, get_settings())
    db.add(
        Project(owner_id=first.id, name="Mine", source_type="empty", volume_name="ca_ws_m", status="ready")
    )
    db.add(User(email="leftover@example.com", password_hash=hash_password("old password"), is_admin=True))
    db.add(User(email="visitor@example.com", password_hash=hash_password("their password")))
    await db.commit()

    rotated = get_settings().model_copy(
        update={"ADMIN_EMAIL": "New@Example.com", "ADMIN_PASSWORD": "a brand new password"}
    )
    admin = await ensure_admin(db, rotated)
    assert admin.id == first.id and admin.email == "new@example.com"  # same account: it keeps its projects
    assert verify_password(admin.password_hash, "a brand new password")
    users = {u.email: u for u in (await db.execute(select(User))).scalars()}
    assert "admin@example.com" not in users  # the old email no longer signs in
    assert not verify_password(users["leftover@example.com"].password_hash, "old password")
    assert not users["leftover@example.com"].is_admin and admin.is_admin
    # Somebody who signed up (ADR 0047) is left alone.
    assert verify_password(users["visitor@example.com"].password_hash, "their password")
    assert not users["visitor@example.com"].is_admin
    owners = (await db.execute(select(Project.owner_id))).scalars().all()
    assert owners == [admin.id]


async def test_login_good_and_bad(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/v1/auth/login", json={**LOGIN, "password": "nope"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_credentials"
    assert r.json()["error"]["message"] == "Email or password is wrong"

    r = await client.post("/api/v1/auth/login", json={**LOGIN, "email": "ADMIN@example.com"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "ca_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["email"] == "admin@example.com"
    assert me.json()["llm_mode"] in {"fake", "live"} and isinstance(me.json()["has_provider_key"], bool)

    out = await client.post("/api/v1/auth/logout")
    assert out.status_code == 204
    client.cookies.clear()
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_cookie_secure_when_the_browser_used_https(client: httpx.AsyncClient) -> None:
    """Plain http://localhost gets no Secure flag; a request that came over HTTPS (Vercel, the tunnel) does."""
    r = await client.post("/api/v1/auth/login", json=LOGIN)
    assert r.status_code == 200 and "secure" not in r.headers["set-cookie"].lower()
    r = await client.post("/api/v1/auth/login", json=LOGIN, headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 200 and "; secure" in r.headers["set-cookie"].lower()


async def test_unauthenticated_is_401(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/projects")
    assert r.status_code == 401
    assert set(r.json()["error"]) == {"code", "message", "details"}


async def test_csrf_origin_check(auth_client: httpx.AsyncClient) -> None:
    body = {"name": "x", "source": {"type": "empty"}}
    r = await auth_client.post("/api/v1/projects", json=body, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_origin"
    # GET needs no origin
    r = await auth_client.get("/api/v1/projects", headers={"Origin": "http://evil.example"})
    assert r.status_code == 200


async def test_login_rate_limit(client: httpx.AsyncClient) -> None:
    codes = []
    for _ in range(12):
        r = await client.post("/api/v1/auth/login", json={**LOGIN, "password": "bad"})
        codes.append(r.status_code)
    assert codes[:10] == [401] * 10
    assert codes[10:] == [429, 429]


async def test_request_id_header(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/healthz")
    assert r.status_code == 200 and r.headers.get("x-request-id")
    r = await client.get("/api/v1/healthz", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"


async def test_validation_error_format(auth_client: httpx.AsyncClient) -> None:
    r = await auth_client.post(
        "/api/v1/projects", json={"name": "", "source": {"type": "git", "url": "ftp://x"}}
    )
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error" and err["details"]["errors"]


async def test_git_url_rejects_credentials(auth_client: httpx.AsyncClient) -> None:
    r = await auth_client.post(
        "/api/v1/projects",
        json={"name": "p", "source": {"type": "git", "url": "https://user:pw@github.com/o/r.git"}},
    )
    assert r.status_code == 422


async def test_projects_crud_and_pagination(auth_client: httpx.AsyncClient) -> None:
    ids = []
    for i in range(5):
        r = await auth_client.post("/api/v1/projects", json={"name": f"p{i}", "source": {"type": "empty"}})
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "importing"
        ids.append(r.json()["id"])

    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, str | int] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        r = await auth_client.get("/api/v1/projects", params=params)
        assert r.status_code == 200
        data = r.json()
        seen += [p["id"] for p in data["items"]]
        pages += 1
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert pages == 3
    assert sorted(seen) == sorted(ids) and len(seen) == len(set(seen))

    assert (await auth_client.get("/api/v1/projects", params={"limit": 500})).status_code == 422

    pid = ids[0]
    r = await auth_client.patch(
        f"/api/v1/projects/{pid}",
        json={"name": "renamed", "verify": {"test": ["pytest -q"]}, "network": "none"},
    )
    assert r.status_code == 200
    assert r.json()["name"] == "renamed"
    assert r.json()["settings"]["verify"]["test"] == ["pytest -q"]
    assert r.json()["settings"]["network"] == "none"

    r = await auth_client.delete(f"/api/v1/projects/{pid}")
    assert r.status_code == 400 and r.json()["error"]["code"] == "confirm_required"
    r = await auth_client.delete(f"/api/v1/projects/{pid}", params={"confirm": "renamed"})
    assert r.status_code == 204
    assert (await auth_client.get(f"/api/v1/projects/{pid}")).status_code == 404


async def test_git_token_never_stored(auth_client: httpx.AsyncClient, db: object) -> None:
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.api.projects import import_token_key
    from app.core.redis import get_redis
    from app.db.models import Job

    assert isinstance(db, AsyncSession)
    r = await auth_client.post(
        "/api/v1/projects",
        json={
            "name": "priv",
            "source": {"type": "git", "url": "https://github.com/o/r.git", "token": "ghp_SECRET"},
        },
    )
    assert r.status_code == 201
    pid = r.json()["id"]
    assert "ghp_SECRET" not in r.text
    job = (await db.execute(select(Job).where(Job.kind == "import_project"))).scalar_one()
    assert "ghp_SECRET" not in str(job.payload)
    assert await get_redis().get(import_token_key(pid)) == "ghp_SECRET"
    assert await get_redis().ttl(import_token_key(pid)) > 0


async def test_openapi_loads(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/openapi.json")
    assert r.status_code == 200
    paths = r.json()["paths"]
    assert "/api/v1/projects" in paths and "/api/v1/auth/login" in paths
