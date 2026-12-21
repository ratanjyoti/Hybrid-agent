"""Auth endpoints (FR-A1, FR-A2)."""
# user authentication.creates the login session

from __future__ import annotations

import hashlib
import ipaddress
import os

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser, SettingsDep
from app.core import keystore
from app.core.errors import AppError
from app.core.keystore import stored_env
from app.core.redis import rate_limit_clear, rate_limit_hit
from app.core.security import COOKIE_NAME, TOKEN_TTL, create_token, verify_login
from app.core.settings import PROVIDER_KEY_ENVS, Settings, env_value
from app.db.models import User

router = APIRouter(prefix="/auth", tags=["auth"])

# ADR 0040. Behind Vercel the address is Vercel's, shared by many visitors, so the per-address limit is a loose second
# layer; the per-account limit is the one that stops guessing.
LOGIN_LIMIT_PER_MINUTE = 30
ACCOUNT_FAILURE_LIMIT = 10
ACCOUNT_WINDOW_S = 15 * 60
RATE_LIMITED = "Too many sign-in attempts. Wait a few minutes and try again."


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1000)


class UserOut(BaseModel):
    id: str
    email: str
    auth_mode: str
    llm_mode: str = "fake"
    # True when at least one provider key env var is set. Key values never leave the server.
    has_provider_key: bool = False
    # True when the server has GITHUB_TOKEN, so a push needs no token in the form (ADR 0020).
    has_github_token: bool = False


def user_out(user: User, settings: Settings) -> UserOut:
    has_key = any(env_value(stored_env.get(name)).strip() for name in PROVIDER_KEY_ENVS)
    return UserOut(
        id=user.id,
        email=user.email,
        auth_mode=settings.AUTH_MODE,
        llm_mode=settings.LLM_MODE,
        has_provider_key=has_key,
        has_github_token=bool(env_value(os.environ.get("GITHUB_TOKEN")).strip()),
    )


@router.post("/login", response_model=UserOut)
async def login(
    body: LoginIn, request: Request, response: Response, db: DB, settings: SettingsDep
) -> UserOut:
    if await rate_limit_hit(f"rl:login:ip:{client_ip(request)}", LOGIN_LIMIT_PER_MINUTE, 60):
        raise AppError(429, "rate_limited", RATE_LIMITED)
    email = body.email.strip().lower()
    # Every attempt counts before the password is checked, so parallel guesses cannot slip past the limit; a good
    # sign-in clears the count, so what it holds is the failures since the last success.
    account_key = f"rl:login:acct:{hashlib.sha256(email.encode()).hexdigest()}"
    if await rate_limit_hit(account_key, ACCOUNT_FAILURE_LIMIT, ACCOUNT_WINDOW_S):
        raise AppError(429, "rate_limited", RATE_LIMITED)
    user = (await db.execute(select(User).where(func.lower(User.email) == email))).scalar_one_or_none()
    ok = verify_login(user.password_hash if user else None, body.password)
    if user is None or not ok:
        raise AppError(401, "invalid_credentials", "Email or password is wrong")
    await rate_limit_clear(account_key)
    response.set_cookie(
        COOKIE_NAME,
        create_token(settings, user.id),
        max_age=int(TOKEN_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=settings.COOKIE_SECURE or came_over_https(request),
        path="/",
    )
    return user_out(user, settings)


def client_ip(request: Request) -> str:
    """The address the sign-in limit counts against. It is the RIGHTMOST X-Forwarded-For entry: the proxy next to us
    writes it (Cloudflare appends the address that connected to it, Caddy replaces the header with its own peer).
    Uvicorn's `request.client` is the leftmost entry, which the browser can choose (QA AUTH-SECURITY-01). Without
    the header the request came straight to us, and the peer address is real."""
    forwarded = request.headers.getlist("x-forwarded-for")
    if forwarded:
        return _ip_or_invalid(",".join(forwarded).split(",")[-1].strip())
    return request.client.host if request.client else "unknown"


def _ip_or_invalid(value: str) -> str:
    """A normalised IP address from `1.2.3.4`, `1.2.3.4:80`, `2001:db8::1` or `[2001:db8::1]:80`. Anything else
    shares one bucket, so made-up values cannot each get a fresh count."""
    host = value
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return "invalid"


def came_over_https(request: Request) -> bool:
    """True when the browser reached us over HTTPS (Vercel and the tunnel, ADR 0019), so the cookie gets `Secure`
    there while http://localhost keeps working. A forged header can only add the flag, never remove it."""
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


@router.post("/logout", status_code=204)
async def logout(response: Response) -> Response:
    response.delete_cookie(COOKIE_NAME, path="/")
    response.status_code = 204
    return response


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser, settings: SettingsDep, db: DB) -> UserOut:
    await keystore.refresh(db)
    return user_out(user, settings)
