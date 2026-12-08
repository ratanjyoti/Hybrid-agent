"""Password hashing, session cookie (JWT) and CSRF origin check (plan section 12)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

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


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def origin_allowed(settings: Settings, method: str, origin: str | None, referer: str | None) -> bool:
    """State-changing requests must carry an Origin equal to the app origin."""
    if method.upper() in SAFE_METHODS:
        return True
    allowed = settings.allowed_origins
    if origin:
        return origin.rstrip("/") in allowed
    if referer:
        return any(referer.startswith(a + "/") or referer == a for a in allowed)
    return False
