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
    # ADR 0019: one `*` covers each deployment's own Vercel URL. ADR 0040: it matches letters and digits only, so a
    # git-branch alias (it has hyphens) is listed in full, and `hybrid-agent-evil-x-team-projects` does not pass.
    s = _settings(
        APP_ORIGIN="http://localhost:3400,https://hybrid-agent-*-team-projects.vercel.app,"
        "https://hybrid-agent-git-main-team-projects.vercel.app"
    )
    for ok in (
        "https://hybrid-agent-git-main-team-projects.vercel.app",
        "https://hybrid-agent-vbvr7atqc-team-projects.vercel.app",
        "https://HYBRID-agent-abc-team-projects.vercel.app/",
    ):
        assert origin_allowed(s, "POST", ok, None), ok
    for bad in (
        "https://hybrid-agent-evil-x-team-projects.vercel.app",
        "https://hybrid-agent-git-other-team-projects.vercel.app",
        "https://hybrid-agent--team-projects.vercel.app",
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
    # Valid base64 JSON with the wrong number of values was a 500 when the caller unpacked it (QA 2026-12-13).
    for values in ([1], ["a", "b", "c"]):
        with pytest.raises(AppError) as exc:
            decode_cursor(encode_cursor(values), 2)
        assert exc.value.code == "bad_cursor"
    assert decode_cursor(encode_cursor(["t", "id"]), 2) == ["t", "id"]


def test_backoff_grows_and_caps() -> None:
    for attempt, base in [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (9, 16)]:
        v = backoff_seconds(attempt)
        assert base * 0.75 <= v <= base * 1.25


def test_redaction() -> None:
    assert "nvapi-" not in redact_text("key nvapi-abcdefghijkl123 here")
    assert REDACTED in redact_text("Authorization: Bearer abcdefghijklmnop")
    assert redact_text("sk-ant-api03-abcdefghijklmnop") == REDACTED
    assert redact_text("AQ.Ab8RN6abcdefghijklmnopqrst") == REDACTED
    assert redact_text("vcp_0123456789abcdef0123456789abcdef") == REDACTED
    out = redact_processor(None, "info", {"event": "x", "password": "hunter2", "nested": {"token": "abc"}})
    assert out["password"] == REDACTED
    assert out["nested"]["token"] == REDACTED
    assert out["event"] == "x"


# ---------------------------------------------------------------------- push helpers (ADR 0020)
def test_push_links_and_errors() -> None:
    from app.api.workspace import _repo_key, check_branch, github_links
    from app.sandbox.workspace import push_error_message

    tree, pr = github_links("https://github.com/Owner/Repo.git", "agent/fix-1", "main")
    assert tree == "https://github.com/Owner/Repo/tree/agent/fix-1"
    assert pr == "https://github.com/Owner/Repo/compare/main...agent/fix-1?expand=1"
    assert github_links("https://github.com/o/r", "b", None) == ("https://github.com/o/r/tree/b", None)
    assert github_links("https://gitlab.com/o/r.git", "b", "main") == (None, None)
    assert _repo_key("https://GitHub.com/o/r.git/") == _repo_key("https://github.com/O/R")
    assert check_branch(" agent/fix_1.2 ") == "agent/fix_1.2"

    assert "already exists" in push_error_message(" ! [rejected] HEAD -> b (fetch first)", has_token=True)
    assert "Add an access token" in push_error_message(
        "fatal: could not read Username for 'https://github.com'", has_token=False
    )
    assert "token was refused" in push_error_message("remote: Invalid username or password.", has_token=True)
    assert "write access" in push_error_message(
        "remote: Permission to o/r.git denied to u.\nfatal: unable to access 'https://github.com/o/r.git/': "
        "The requested URL returned error: 403",
        has_token=True,
    )
    assert "not found" in push_error_message("remote: Repository not found.", has_token=True)
    assert "could not be reached" in push_error_message(
        "fatal: unable to access 'x': Could not resolve host: x", has_token=False
    )


# ---------------------------------------------------------------------- provider key store (ADR 0021)
def test_keystore_encryption_and_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import keystore

    token = keystore.encrypt("sk-secret-value-1234", secret="s1" * 20)
    assert "sk-secret" not in token
    assert keystore.decrypt(token, secret="s1" * 20) == "sk-secret-value-1234"
    assert keystore.decrypt(token, secret="s2" * 20) is None
    assert keystore.decrypt("not-a-token", secret="s1" * 20) is None
    assert keystore.last4("sk-secret-value-1234") == "1234" and keystore.last4("short") == ""
    assert "OLLAMA_API_BASE" not in keystore.EDITABLE_KEYS and "NVIDIA_API_KEY_2" in keystore.EDITABLE_KEYS

    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    keystore.reset_for_tests()
    try:
        assert keystore.stored_env.get("OPENAI_API_KEY") == "from-env"
        keystore._keys["OPENAI_API_KEY"] = "from-app"
        assert keystore.stored_env["OPENAI_API_KEY"] == "from-app"
        assert "OPENAI_API_KEY" in set(keystore.stored_env)
        assert keystore.stored_env.get("NO_SUCH_VAR_X") is None
    finally:
        keystore.reset_for_tests()
