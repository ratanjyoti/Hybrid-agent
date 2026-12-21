"""Password hashing, session cookie (JWT) and CSRF origin check (plan section 12)."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any
from urllib.parse import urlsplit

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.settings import Settings

COOKIE_NAME = "ca_session"
TOKEN_TTL = timedelta(hours=12)
_ALG = "HS256"
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


@cache
def _dummy_hash() -> str:
    """A hash of a random password nobody knows, made once per process with the same parameters as real hashes."""
    return _hasher.hash(secrets.token_urlsafe(24))


def verify_login(password_hash: str | None, password: str) -> bool:
    """Check a sign-in. An unknown email (`password_hash` None) still costs one Argon2 verify, so the answer time does
    not show whether an account exists (QA AUTH-SECURITY-06, ADR 0040)."""
    if password_hash is None:
        verify_password(_dummy_hash(), password)
        return False
    return verify_password(password_hash, password)


def create_token(settings: Settings, user_id: str, now: datetime | None = None) -> str:
    issued = now or datetime.now(UTC)
    payload = {"sub": user_id, "iat": int(issued.timestamp()), "exp": int((issued + TOKEN_TTL).timestamp())}
    return jwt.encode(payload, settings.APP_SECRET_KEY, algorithm=_ALG)


def decode_token(settings: Settings, token: str) -> dict[str, Any] | None:
    try:
        data: dict[str, Any] = jwt.decode(token, settings.APP_SECRET_KEY, algorithms=[_ALG])
        return data
    except jwt.PyJWTError:
        return None


def create_upload_token(settings: Settings, project_id: str) -> str:
    """Lets a worker on another machine fetch one uploaded zip (ADR 0047). It has no `sub`, so it signs nobody in."""
    exp = int((datetime.now(UTC) + timedelta(minutes=5)).timestamp())
    return jwt.encode({"upload": project_id, "exp": exp}, settings.APP_SECRET_KEY, algorithm=_ALG)


def upload_token_valid(settings: Settings, token: str, project_id: str) -> bool:
    data = decode_token(settings, token)
    return data is not None and data.get("upload") == project_id


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def origin_matches(origin: str, allowed: set[str]) -> bool:
    """Exact match, or an entry with one `*` that stands for one run of letters and digits, e.g.
    `https://my-app-*-my-team.vercel.app` for each deployment's own Vercel address (ADR 0019). A `*` matches no dot,
    so it cannot reach into another domain, and no hyphen, so `my-app-evil-x-my-team` does not pass (ADR 0040)."""
    origin = origin.rstrip("/").lower()
    for a in allowed:
        a = a.lower()
        if "*" not in a:
            if origin == a:
                return True
        elif a.count("*") == 1:
            head, tail = a.split("*")
            if re.fullmatch(re.escape(head) + r"[a-z0-9]+" + re.escape(tail), origin):
                return True
    return False


def origin_allowed(settings: Settings, method: str, origin: str | None, referer: str | None) -> bool:
    """State-changing requests must carry an Origin equal to the app origin."""
    if method.upper() in SAFE_METHODS:
        return True
    allowed = settings.allowed_origins
    if origin:
        return origin_matches(origin, allowed)
    if referer:
        parts = urlsplit(referer)
        return bool(parts.scheme and parts.netloc) and origin_matches(
            f"{parts.scheme}://{parts.netloc}", allowed
        )
    return False
