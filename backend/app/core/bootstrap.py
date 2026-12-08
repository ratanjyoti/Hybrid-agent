"""Startup tasks: the admin user from env (FR-A1)."""

from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.security import hash_password, verify_password
from app.core.settings import Settings
from app.db.models import User

log = get_logger(__name__)


async def ensure_admin(db: AsyncSession, settings: Settings) -> User:
    """Create the admin user, or update its password hash when ADMIN_PASSWORD changed in env."""
    email = settings.ADMIN_EMAIL.strip().lower()
    password = settings.ADMIN_PASSWORD or secrets.token_urlsafe(
        24
    )  # AUTH_MODE=none: unusable random password
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        user = User(email=email, password_hash=hash_password(password))
        db.add(user)
        await db.commit()
        log.info("auth.admin_created", email=email)
    elif settings.ADMIN_PASSWORD and not verify_password(user.password_hash, settings.ADMIN_PASSWORD):
        user.password_hash = hash_password(settings.ADMIN_PASSWORD)
        await db.commit()
        log.info("auth.admin_password_updated", email=email)
    return user
