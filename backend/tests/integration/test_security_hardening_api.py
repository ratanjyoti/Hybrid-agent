"""Security fixes from the QA pass of 2026-12-14 against the real database and Redis (ADR 0040)."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

pytestmark = pytest.mark.integration

LOGIN = {"email": "admin@example.com", "password": "correct horse battery staple"}
NUL_CURSOR = base64.urlsafe_b64encode(json.dumps(["2026-01-01T00:00:00+00:00", "\u0000"]).encode()).decode()


async def test_rotating_x_forwarded_for_does_not_reset_the_sign_in_limit(client: httpx.AsyncClient) -> None:
    from app.core.redis import get_redis

    codes = []
    for i in range(11):
        # The leftmost entry is the client's choice; the proxy in front of us (Cloudflare, Caddy) writes the last.
        headers = {"X-Forwarded-For": f"203.0.113.{i}, 198.51.100.7"}
        r = await client.post("/api/v1/auth/login", json={**LOGIN, "password": "bad"}, headers=headers)
        codes.append(r.status_code)
    assert codes == [401] * 10 + [429]
    r = await client.post("/api/v1/auth/login", json=LOGIN, headers={"X-Forwarded-For": "203.0.113.200"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"

    redis = get_redis()
    keys = sorted([k async for k in redis.scan_iter("rl:login:*")])
    ip_keys = [k for k in keys if k.startswith("rl:login:ip:")]
    assert ip_keys == ["rl:login:ip:198.51.100.7", "rl:login:ip:203.0.113.200"]
    account = next(k for k in keys if k.startswith("rl:login:acct:"))
    assert 0 < await redis.ttl(account) <= 15 * 60
    assert 0 < await redis.ttl("rl:login:ip:198.51.100.7") <= 60


async def test_a_good_sign_in_clears_the_account_count(client: httpx.AsyncClient) -> None:
    for _ in range(9):
        assert (await client.post("/api/v1/auth/login", json={**LOGIN, "password": "bad"})).status_code == 401
    assert (await client.post("/api/v1/auth/login", json=LOGIN)).status_code == 200
    for _ in range(10):
        assert (await client.post("/api/v1/auth/login", json={**LOGIN, "password": "bad"})).status_code == 401


async def test_the_window_is_not_extended_by_more_hits() -> None:
    from app.core.redis import get_redis, rate_limit_hit

    await get_redis().delete("rl:test:window")
    assert not await rate_limit_hit("rl:test:window", 2, 100)
    await get_redis().expire("rl:test:window", 5)
    assert not await rate_limit_hit("rl:test:window", 2, 100)
    assert await rate_limit_hit("rl:test:window", 2, 100)
    assert 0 < await get_redis().ttl("rl:test:window") <= 5


async def test_a_nul_in_a_cursor_is_a_bad_cursor(auth_client: httpx.AsyncClient, admin: object) -> None:
    from app.db.models import Project
    from app.db.models import Session as SessionRow
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as db:
        project = Project(
            owner_id=admin.id,  # type: ignore[attr-defined]
            name="Cursor checks",
            source_type="empty",
            volume_name="ca_ws_cursor_checks",
            status="ready",
        )
        db.add(project)
        await db.flush()
        session = SessionRow(project_id=project.id)
        db.add(session)
        await db.commit()
        pid, sid = project.id, session.id

    for url in (
        "/api/v1/projects",
        "/api/v1/sessions",
        f"/api/v1/projects/{pid}/sessions",
        f"/api/v1/sessions/{sid}/messages",
    ):
        r = await auth_client.get(url, params={"cursor": NUL_CURSOR})
        assert r.status_code == 400 and r.json()["error"]["code"] == "bad_cursor", (url, r.text)


async def test_api_answers_are_no_store(auth_client: httpx.AsyncClient) -> None:
    r = await auth_client.get("/api/v1/auth/me")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"


async def test_openapi_through_a_proxy_needs_sign_in(client: httpx.AsyncClient) -> None:
    proxied = {"X-Forwarded-For": "203.0.113.9"}
    r = await client.get("/api/v1/openapi.json", headers=proxied)
    assert r.status_code == 401
    assert (await client.post("/api/v1/auth/login", json=LOGIN)).status_code == 200
    r = await client.get("/api/v1/openapi.json", headers=proxied)
    assert r.status_code == 200 and "/api/v1/projects" in r.json()["paths"]
