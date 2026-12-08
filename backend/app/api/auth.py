"""Auth endpoints (FR-A1, FR-A2)."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser, SettingsDep
from app.core.errors import AppError
from app.core.redis import rate_limit_hit
from app.core.security import COOKIE_NAME, TOKEN_TTL, create_token, verify_password
from app.db.models import User

router = APIRouter(prefix="/auth", tags=["auth"])

LOGIN_LIMIT_PER_MINUTE = 10


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1000)


class UserOut(BaseModel):
    id: str
    email: str
    auth_mode: str


@router.post("/login", response_model=UserOut)
async def login(
    body: LoginIn, request: Request, response: Response, db: DB, settings: SettingsDep
) -> UserOut:
    ip = request.client.host if request.client else "unknown"
    if await rate_limit_hit(f"rl:login:{ip}", LOGIN_LIMIT_PER_MINUTE, 60):
        raise AppError(429, "rate_limited", "Too many sign-in attempts. Wait a minute and try again.")
    user = (
        await db.execute(select(User).where(func.lower(User.email) == body.email.strip().lower()))
    ).scalar_one_or_none()
    if user is None or not verify_password(user.password_hash, body.password):
        raise AppError(401, "invalid_credentials", "Email or password is wrong")
    response.set_cookie(
        COOKIE_NAME,
        create_token(settings, user.id),
        max_age=int(TOKEN_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=settings.COOKIE_SECURE,
        path="/",
    )
    return UserOut(id=user.id, email=user.email, auth_mode=settings.AUTH_MODE)


@router.post("/logout", status_code=204)
async def logout(response: Response) -> Response:
    response.delete_cookie(COOKIE_NAME, path="/")
    response.status_code = 204
    return response


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser, settings: SettingsDep) -> UserOut:
    return UserOut(id=user.id, email=user.email, auth_mode=settings.AUTH_MODE)
