"""Common API dependencies: database session, current user."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.security import COOKIE_NAME, decode_token
from app.core.settings import Settings, get_settings
from app.db.models import User
from app.db.session import get_db

DB = Annotated[AsyncSession, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


async def current_user(request: Request, db: DB, settings: SettingsDep) -> User:
    if settings.AUTH_MODE == "none":
        email = settings.ADMIN_EMAIL.strip().lower()
        user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
        if user is None:
            raise AppError(503, "not_ready", "The admin user is not created yet")
        return user
    token = request.cookies.get(COOKIE_NAME)
    data = decode_token(settings, token) if token else None
    if not data:
        raise AppError(401, "unauthorized", "Sign in to continue")
    user = await db.get(User, str(data.get("sub")))
    if user is None:
        raise AppError(401, "unauthorized", "Sign in to continue")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def admin_user(user: CurrentUser) -> User:
    """For everything that belongs to the installation and not to one user: keys, routing, evaluations (ADR 0047)."""
    if not user.is_admin:
        raise AppError(403, "admin_only", "Only the admin can do this")
    return user


AdminUser = Annotated[User, Depends(admin_user)]
