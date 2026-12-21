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
    """Create the admin user, or update its password hash when ADMIN_PASSWORD changed in env.

    There is one admin (FR-A1). When ADMIN_EMAIL changes, the existing admin is renamed, so it keeps its projects, and
    every other admin account gets an unusable password: before, a new user was created, the old email and password
    still signed in (for instance after rotating a leaked password), and the new admin saw none of the old projects.
    People who signed up (ADR 0047) are not admins and are left alone.
    """
    email = settings.ADMIN_EMAIL.strip().lower()
    password = settings.ADMIN_PASSWORD or secrets.token_urlsafe(
        24
    )  # AUTH_MODE=none: unusable random password
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None:
        oldest = (
            await db.execute(select(User).where(User.is_admin).order_by(User.created_at, User.id).limit(1))
        ).scalar_one_or_none()
        if oldest is None:
            user = User(email=email, password_hash=hash_password(password), is_admin=True)
            db.add(user)
            log.info("auth.admin_created", email=email)
        else:
            user, oldest.email = oldest, email
            user.password_hash = hash_password(password)
            log.info("auth.admin_renamed", email=email)
        await db.commit()
    elif settings.ADMIN_PASSWORD and not verify_password(user.password_hash, settings.ADMIN_PASSWORD):
        user.password_hash = hash_password(settings.ADMIN_PASSWORD)
        await db.commit()
        log.info("auth.admin_password_updated", email=email)
    if not user.is_admin:  # ADMIN_EMAIL now names somebody who had signed up
        user.is_admin = True
        await db.commit()
    others = (await db.execute(select(User).where(User.is_admin, User.id != user.id))).scalars().all()
    for other in others:  # kept (they may own projects), but they can no longer sign in
        other.password_hash, other.is_admin = hash_password(secrets.token_urlsafe(24)), False
        log.info("auth.other_user_locked", email=other.email)
    if others:
        await db.commit()
    return user
