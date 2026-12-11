"""Unit tests: security, settings validation, pagination cursors, backoff, log redaction."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.api.pagination import decode_cursor, encode_cursor
from app.core.errors import AppError
from app.core.logging import REDACTED, redact_processor, redact_text
from app.core.security import create_token, decode_token, hash_password, origin_allowed, verify_password
from app.core.settings import Settings
from app.jobs.queue import backoff_seconds


def _settings(**kw: object) -> Settings:
    base: dict[str, object] = {"APP_SECRET_KEY": "x" * 40, "ADMIN_PASSWORD": "pw", "APP_PORT": 3400}
    base.update(kw)
    return Settings(**base)  # type: ignore[arg-type]


def test_password_hash_roundtrip() -> None:
    h = hash_password("s3cret")
    assert h != "s3cret"
    assert verify_password(h, "s3cret")
    assert not verify_password(h, "wrong")
    assert not verify_password("not-a-hash", "s3cret")


def test_token_roundtrip_and_expiry() -> None:
    s = _settings()
    tok = create_token(s, "user1")
    assert decode_token(s, tok)["sub"] == "user1"  # type: ignore[index]
    old = create_token(s, "user1", now=datetime.now(UTC) - timedelta(hours=13))
    assert decode_token(s, old) is None
    assert decode_token(_settings(APP_SECRET_KEY="y" * 40), tok) is None


@pytest.mark.parametrize(
    ("method", "origin", "referer", "ok"),
    [
        ("GET", None, None, True),
        ("POST", "http://localhost:3400", None, True),
        ("POST", "http://127.0.0.1:3400", None, True),
        ("POST", "http://evil.example", None, False),
        ("POST", None, None, False),
        ("DELETE", None, "http://localhost:3400/projects", True),
        ("PUT", None, "http://localhost:34000/x", False),
    ],
)
def test_origin_check(method: str, origin: str | None, referer: str | None, ok: bool) -> None:
    assert origin_allowed(_settings(), method, origin, referer) is ok


def test_origin_check_custom_origin() -> None:
    s = _settings(APP_ORIGIN="https://agent.example.com")
    assert origin_allowed(s, "POST", "https://agent.example.com", None)
    assert not origin_allowed(s, "POST", "http://localhost:3400", None)


def test_origin_check_several_origins() -> None:
    # ADR 0018: the local proxy and a Vercel frontend, comma-separated; the first one is the app's own address.
    s = _settings(APP_ORIGIN="http://localhost:3400, https://hybrid-agent.vercel.app/")
    assert s.origin == "http://localhost:3400"
    assert origin_allowed(s, "POST", "https://hybrid-agent.vercel.app", None)
    assert origin_allowed(s, "POST", "http://localhost:3400", None)
    assert not origin_allowed(s, "POST", "https://evil.example.com", None)


def test_origin_check_pattern_for_one_vercel_project() -> None:
    # ADR 0019: one `*` covers the project's other Vercel addresses (git branch alias, each deployment's own URL).
    s = _settings(APP_ORIGIN="http://localhost:3400,https://hybrid-agent-*-team-projects.vercel.app")
    for ok in (
        "https://hybrid-agent-git-main-team-projects.vercel.app",
        "https://hybrid-agent-vbvr7atqc-team-projects.vercel.app",
        "https://HYBRID-agent-abc-team-projects.vercel.app/",
    ):
        assert origin_allowed(s, "POST", ok, None), ok
    for bad in (
        "https://hybrid-agent--team-projects.vercel.app.evil.com",
        "https://hybrid-agent-x.evil.com-team-projects.vercel.app",
        "https://hybrid-agent-a.b-team-projects.vercel.app",
        "https://hybrid-agent-team-projects.vercel.app",
        "http://hybrid-agent-git-main-team-projects.vercel.app",
        "https://evil.example.com",
    ):
        assert not origin_allowed(s, "POST", bad, None), bad
    assert origin_allowed(s, "POST", None, "https://hybrid-agent-git-main-team-projects.vercel.app/sign-in")
    assert not origin_allowed(
        s, "POST", None, "https://hybrid-agent-git-main-team-projects.vercel.app.evil.com/x"
    )


def test_startup_refuses_auth_none_off_loopback() -> None:
    with pytest.raises(RuntimeError, match="AUTH_MODE=none"):
        _settings(AUTH_MODE="none", APP_BIND="0.0.0.0").validate_startup()
    _settings(AUTH_MODE="none", APP_BIND="127.0.0.1").validate_startup()


def test_startup_requires_secret_and_password() -> None:
    with pytest.raises(RuntimeError, match="APP_SECRET_KEY"):
        _settings(APP_SECRET_KEY="short").validate_startup()
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        _settings(ADMIN_PASSWORD="").validate_startup()


def test_cursor_roundtrip() -> None:
    ts = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    cur = encode_cursor([ts, "01ABC"])
    assert decode_cursor(cur) == [ts.isoformat(), "01ABC"]


def test_bad_cursor() -> None:
    with pytest.raises(AppError) as exc:
        decode_cursor("not!!base64")
    assert exc.value.code == "bad_cursor"


def test_backoff_grows_and_caps() -> None:
    for attempt, base in [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (9, 16)]:
        v = backoff_seconds(attempt)
        assert base * 0.75 <= v <= base * 1.25


def test_redaction() -> None:
    assert "nvapi-" not in redact_text("key nvapi-abcdefghijkl123 here")
    assert REDACTED in redact_text("Authorization: Bearer abcdefghijklmnop")
    assert redact_text("sk-ant-api03-abcdefghijklmnop") == REDACTED
    out = redact_processor(None, "info", {"event": "x", "password": "hunter2", "nested": {"token": "abc"}})
    assert out["password"] == REDACTED
    assert out["nested"]["token"] == REDACTED
    assert out["event"] == "x"
