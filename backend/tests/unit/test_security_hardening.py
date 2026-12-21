"""Security fixes from the QA pass of 2026-12-14 (ADR 0040): sign-in limits that a forged X-Forwarded-For cannot
dodge, one Argon2 verify per sign-in, cursor checks, request ids, header decoding, no-store and the API docs."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from app.api import auth
from app.api.middleware import RequestContextMiddleware
from app.api.pagination import decode_cursor, encode_cursor, parse_id
from app.api.sessions import _page_after
from app.core import security
from app.core.errors import AppError, install_error_handlers
from app.core.ids import new_id
from app.core.security import COOKIE_NAME, create_token, hash_password, origin_matches, verify_login
from app.core.settings import Settings, get_settings
from app.db.models import Session as SessionRow
from app.db.session import get_db
from app.main import create_app

EMAIL = "admin@example.com"
PASSWORD = "correct horse battery staple"


def _settings() -> Settings:
    return Settings(APP_SECRET_KEY="x" * 40, ADMIN_PASSWORD="pw", APP_PORT=3400, AUTH_MODE="password")


# ---------------------------------------------------------------------- a small Redis stand-in
class FakeRedis:
    """INCR, EXPIRE NX and DEL, enough for the fixed-window counters."""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    def pipeline(self, transaction: bool = True) -> _Pipe:
        assert transaction
        return _Pipe(self)

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)
        self.ttls.pop(key, None)

    def end_windows(self) -> None:
        self.values.clear()
        self.ttls.clear()


class _Pipe:
    def __init__(self, redis: FakeRedis) -> None:
        self.redis = redis
        self.ops: list[tuple[Any, ...]] = []

    async def __aenter__(self) -> _Pipe:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def incr(self, key: str) -> None:
        self.ops.append(("incr", key))

    def expire(self, key: str, seconds: int, nx: bool = False) -> None:
        self.ops.append(("expire", key, seconds, nx))

    async def execute(self) -> list[Any]:
        out: list[Any] = []
        for op in self.ops:
            if op[0] == "incr":
                self.redis.values[op[1]] = self.redis.values.get(op[1], 0) + 1
                out.append(self.redis.values[op[1]])
            else:
                _, key, seconds, nx = op
                if nx and key in self.redis.ttls:
                    out.append(False)
                else:
                    self.redis.ttls[key] = seconds
                    out.append(True)
        return out


class FakeDB:
    """Answers the sign-in query: the user whose email is the statement's parameter."""

    def __init__(self, users: dict[str, Any]) -> None:
        self.users = users

    async def execute(self, stmt: Any) -> Any:
        email = next(iter(stmt.compile().params.values()))
        return SimpleNamespace(scalar_one_or_none=lambda: self.users.get(email))

    async def get(self, _model: Any, key: str) -> Any:
        return next((u for u in self.users.values() if u.id == key), None)


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr("app.core.redis._client", fake)
    return fake


@pytest.fixture
def admin() -> SimpleNamespace:
    return SimpleNamespace(id=new_id(), email=EMAIL, password_hash=hash_password(PASSWORD), is_admin=True)


@pytest.fixture
def login_client(redis: FakeRedis, admin: SimpleNamespace) -> TestClient:
    db = FakeDB({EMAIL: admin})

    async def fake_db() -> AsyncIterator[FakeDB]:
        yield db

    app = FastAPI()
    install_error_handlers(app)
    app.include_router(auth.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[get_settings] = _settings
    return TestClient(app)


def _login(client: TestClient, email: str, password: str, xff: str | None = None) -> int:
    headers = {"X-Forwarded-For": xff} if xff else {}
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password}, headers=headers)
    return r.status_code


# ---------------------------------------------------------------------- AUTH-SECURITY-01: sign-in limits
PEER = ("10.0.0.5", 1234)


def _request(headers: list[tuple[bytes, bytes]], client: tuple[str, int] | None = PEER) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers, "client": client})


def test_client_ip_is_the_rightmost_forwarded_entry() -> None:
    # Cloudflare appends the address that connected to it; the leftmost entry is whatever the browser sent.
    assert auth.client_ip(_request([(b"x-forwarded-for", b"203.0.113.77, 122.179.88.47")])) == "122.179.88.47"
    two = [(b"x-forwarded-for", b"203.0.113.77"), (b"x-forwarded-for", b"198.51.100.9")]
    assert auth.client_ip(_request(two)) == "198.51.100.9"
    assert auth.client_ip(_request([(b"x-forwarded-for", b"1.2.3.4:5678")])) == "1.2.3.4"
    assert auth.client_ip(_request([(b"x-forwarded-for", b"[2001:DB8::1]:443")])) == "2001:db8::1"
    assert auth.client_ip(_request([(b"x-forwarded-for", b"2001:db8::1")])) == "2001:db8::1"
    # Made-up values share one bucket, and a header that ends empty never falls back to the client's own choice.
    assert auth.client_ip(_request([(b"x-forwarded-for", b"qa-<script>")])) == "invalid"
    assert auth.client_ip(_request([(b"x-forwarded-for", b"1.2.3.4, ")])) == "invalid"
    # No proxy: the peer address.
    assert auth.client_ip(_request([])) == "10.0.0.5"
    assert auth.client_ip(_request([], client=None)) == "unknown"


def test_ten_failures_lock_the_account_for_a_window(login_client: TestClient, redis: FakeRedis) -> None:
    # Each request claims a new address, as an attacker rotating X-Forwarded-For would; the proxy's entry is last.
    codes = [_login(login_client, EMAIL, "wrong", f"198.51.100.{i}, 203.0.113.1") for i in range(10)]
    assert codes == [401] * 10
    # Even the right password is refused now.
    assert _login(login_client, EMAIL, PASSWORD, "198.51.100.99, 203.0.113.2") == 429
    assert _login(login_client, " ADMIN@example.com ", PASSWORD, "203.0.113.3") == 429  # same account
    account = [k for k in redis.values if k.startswith("rl:login:acct:")]
    assert len(account) == 1 and redis.ttls[account[0]] == 15 * 60
    assert EMAIL not in account[0]  # the key holds a hash, not the email
    # Another email has its own count.
    assert _login(login_client, "someone@example.com", "wrong", "203.0.113.4") == 401
    redis.end_windows()
    assert _login(login_client, EMAIL, PASSWORD, "203.0.113.5") == 200


def test_a_good_sign_in_clears_the_failures(login_client: TestClient, redis: FakeRedis) -> None:
    assert [_login(login_client, EMAIL, "wrong") for _ in range(9)] == [401] * 9
    assert _login(login_client, EMAIL, PASSWORD) == 200
    assert not [k for k in redis.values if k.startswith("rl:login:acct:")]
    assert [_login(login_client, EMAIL, "wrong") for _ in range(10)] == [401] * 10
    assert _login(login_client, EMAIL, "wrong") == 429


def test_a_forged_address_does_not_get_a_fresh_bucket(
    login_client: TestClient, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No Argon2 work: this test only counts requests. Each one uses a new email, so no account limit applies.
    monkeypatch.setattr(auth, "verify_login", lambda _h, _p: False)
    codes = [_login(login_client, f"u{i}@x.example", "x", f"198.51.100.{i}, 203.0.113.7") for i in range(31)]
    assert codes == [401] * 30 + [429]
    assert redis.values["rl:login:ip:203.0.113.7"] == 31
    assert not [k for k in redis.values if k.startswith("rl:login:ip:198.51.100.")]
    assert redis.ttls["rl:login:ip:203.0.113.7"] == 60


# ---------------------------------------------------------------------- AUTH-SECURITY-06: one Argon2 verify
def test_an_unknown_email_costs_one_verify_too(monkeypatch: pytest.MonkeyPatch) -> None:
    real = hash_password("pw")
    assert verify_login(real, "pw") and not verify_login(real, "nope")
    assert not verify_login(None, "pw")
    assert security._dummy_hash().startswith("$argon2")
    calls: list[str] = []

    def spy(password_hash: str, password: str) -> bool:
        calls.append(password_hash)
        return True  # even a match on the dummy hash is a failure

    monkeypatch.setattr(security, "verify_password", spy)
    assert verify_login(None, "pw") is False
    assert calls == [security._dummy_hash()]
    assert verify_login(real, "pw") is True
    assert calls[-1] == real


# ---------------------------------------------------------------------- AUTH-SECURITY-03: cursors
def _raw_cursor(values: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "values",
    [
        ["2026-01-01T00:00:00+00:00", "\u0000"],
        ["2026-01-01T00:00:00+00:00", 5],
        [None, "01M9TTD08BNMWERW7RD2PJX32H"],
        ["2026-01-01T00:00:00+00:00", ["x"]],
    ],
)
def test_cursor_values_must_be_plain_strings(values: list[Any]) -> None:
    with pytest.raises(AppError) as exc:
        decode_cursor(_raw_cursor(values), 2)
    assert exc.value.status == 400 and exc.value.code == "bad_cursor"


def test_cursor_with_a_lone_surrogate_is_bad() -> None:
    raw = base64.urlsafe_b64encode(b'["2026-01-01T00:00:00+00:00","\\ud800"]').decode()
    with pytest.raises(AppError) as exc:
        decode_cursor(raw, 2)
    assert exc.value.code == "bad_cursor"


def test_cursor_id_must_be_a_ulid() -> None:
    good = new_id()
    assert parse_id(good) == good
    nul = "01M9TTD08BNMWERW7RD2PJX32\u0000"
    for bad in ("abc", good.lower(), good[:-1], good + "0", "I" * 26, nul, 5, None):
        with pytest.raises(AppError) as exc:
            parse_id(bad)
        assert exc.value.code == "bad_cursor"


def test_session_pages_refuse_a_made_up_id() -> None:
    ts = datetime(2026, 1, 1, tzinfo=UTC)
    stmt = select(SessionRow)
    for rid in ("abc", "\u0000"):
        with pytest.raises(AppError) as exc:
            _page_after(stmt, encode_cursor([ts, rid]), SessionRow.updated_at, SessionRow.id)
        assert exc.value.code == "bad_cursor"
    assert _page_after(stmt, encode_cursor([ts, new_id()]), SessionRow.updated_at, SessionRow.id) is not stmt


# ---------------------------------------------------------------------- AUTH-SECURITY-07: origin wildcard
def test_origin_wildcard_matches_one_run_of_letters_and_digits() -> None:
    allowed = {"https://hybrid-agent-*-scope.vercel.app"}
    assert origin_matches("https://hybrid-agent-vbvr7atqc-scope.vercel.app", allowed)
    for bad in (
        "https://hybrid-agent-evil-x-scope.vercel.app",
        "https://hybrid-agent-git-main-scope.vercel.app",
        "https://hybrid-agent--scope.vercel.app",
        "https://hybrid-agent-a.b-scope.vercel.app",
        "https://hybrid-agent-a_b-scope.vercel.app",
    ):
        assert not origin_matches(bad, allowed), bad


# ---------------------------------------------------------------------- middleware: 08, 09 and 04
async def _call(
    headers: list[tuple[bytes, bytes]],
    *,
    path: str = "/api/v1/healthz",
    method: str = "GET",
    inner_headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict[bytes, list[bytes]], list[str]]:
    """Run the middleware around a tiny app; returns the status, the response headers and the request ids it saw."""
    seen: list[str] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        seen.append(structlog.contextvars.get_contextvars()["request_id"])
        await send({"type": "http.response.start", "status": 200, "headers": list(inner_headers or [])})
        await send({"type": "http.response.body", "body": b"{}"})

    sent: list[dict[str, Any]] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {"type": "http", "method": method, "path": path, "headers": headers}
    await RequestContextMiddleware(inner)(scope, receive, send)
    start = sent[0]
    out: dict[bytes, list[bytes]] = {}
    for k, v in start["headers"]:
        out.setdefault(k, []).append(v)
    return start["status"], out, seen


async def test_a_plain_client_request_id_is_kept() -> None:
    _, headers, seen = await _call([(b"x-request-id", b"qa-auth.42_X")])
    assert headers[b"x-request-id"] == [b"qa-auth.42_X"] and seen == ["qa-auth.42_X"]


@pytest.mark.parametrize("value", [b"qa-auth-<script>", b"A" * 65, b"a b", b"caf\xe9", b""])
async def test_an_odd_client_request_id_is_replaced(value: bytes) -> None:
    _, headers, seen = await _call([(b"x-request-id", value)])
    rid = headers[b"x-request-id"][0].decode()
    assert rid == seen[0] and len(rid) == 26 and parse_id(rid) == rid


async def test_a_header_that_is_not_utf8_is_no_500() -> None:
    status, _, _ = await _call([(b"x-qa-verify", b"caf\xe9"), (b"referer", b"https://x.example/caf\xe9")])
    assert status == 200


async def test_api_answers_are_no_store_unless_they_set_their_own() -> None:
    _, headers, _ = await _call([])
    assert headers[b"cache-control"] == [b"no-store"]
    sse = [(b"cache-control", b"no-cache, no-transform")]
    _, headers, _ = await _call([], inner_headers=sse)
    assert headers[b"cache-control"] == [b"no-cache, no-transform"]
    _, headers, _ = await _call([], path="/healthz")
    assert b"cache-control" not in headers


async def test_csrf_refusal_is_no_store_too() -> None:
    status, headers, _ = await _call([(b"origin", b"https://evil.example")], method="POST")
    assert status == 403 and headers[b"cache-control"] == [b"no-store"]


# ---------------------------------------------------------------------- AUTH-SECURITY-05: API docs
@pytest.fixture
def app_client(admin: SimpleNamespace) -> TestClient:
    db = FakeDB({EMAIL: admin})

    async def fake_db() -> AsyncIterator[FakeDB]:
        yield db

    app = create_app()
    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[get_settings] = _settings
    return TestClient(app)


def test_docs_need_sign_in_through_a_proxy(app_client: TestClient, admin: SimpleNamespace) -> None:
    proxied = {"X-Forwarded-For": "203.0.113.7"}
    for url in ("/api/v1/openapi.json", "/api/v1/docs"):
        r = app_client.get(url, headers=proxied)
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized", url
        assert r.headers["cache-control"] == "no-store"
    signed_in = {**proxied, "Cookie": f"{COOKIE_NAME}={create_token(_settings(), admin.id)}"}
    r = app_client.get("/api/v1/openapi.json", headers=signed_in)
    assert r.status_code == 200 and "/api/v1/auth/login" in r.json()["paths"]
    assert app_client.get("/api/v1/docs", headers=signed_in).status_code == 200


def test_docs_stay_open_to_direct_requests(app_client: TestClient) -> None:
    # `npm run gen:api` reads the schema from http://api:8000 with no cookie and no proxy in between.
    r = app_client.get("/api/v1/openapi.json")
    assert r.status_code == 200
    paths = r.json()["paths"]
    assert "/api/v1/projects" in paths and "/api/v1/openapi.json" not in paths and "/api/v1/docs" not in paths
    page = app_client.get("/api/v1/docs")
    assert page.status_code == 200 and "swagger-ui" in page.text and "/api/v1/openapi.json" in page.text
