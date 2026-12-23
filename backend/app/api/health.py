"""Health endpoints. They never call models (NFR-9)."""

# Checks whether the backend is working
# backend server and PostgreSQL and Redis are available
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.presence import worker_online
from app.core.redis import get_redis
from app.core.settings import get_settings
from app.db.session import get_engine
from app.registry.registry import get_registry

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


class StatusOut(BaseModel):
    signup_enabled: bool
    # False: messages wait in the queue until the worker is back.
    worker_online: bool
    # Messages go to Google's free Gemini service: the sign-up page explains what that means (ADR 0048).
    gemini_free_tier: bool
    # Some steps go to Anthropic's Claude API (a Claude endpoint has its key): the sign-up page says so (ADR 0054).
    claude_models: bool
    # Projects that nobody uses for this many days can lose their files (ADR 0049). 0: files are kept.
    files_kept_days: int


@router.get("/status", response_model=StatusOut)
async def status() -> StatusOut:
    """What the web app shows before sign-in and in its "agent is offline" note (ADR 0047). No sign-in needed."""
    try:
        online = await worker_online(get_redis())
    except Exception:
        online = False
    settings = get_settings()
    registry = get_registry()
    claude_models = settings.LLM_MODE != "fake" and any(
        ep.provider == "anthropic" and registry.has_key(ep) for _, _, ep in registry.all_endpoints()
    )
    return StatusOut(
        signup_enabled=settings.SIGNUP_ENABLED,
        worker_online=online,
        gemini_free_tier=settings.GEMINI_FREE_TIER,
        claude_models=claude_models,
        files_kept_days=settings.SANDBOX_KEEP_DAYS if settings.SANDBOX_BACKEND == "vercel" else 0,
    )


async def _check_db() -> tuple[bool, str]:
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
            try:
                row = (await conn.execute(text("SELECT version_num FROM alembic_version"))).first()
            except Exception:
                return False, "migrations not applied"
            return True, row[0] if row else "empty"
    except Exception as exc:
        return False, type(exc).__name__


async def _check_redis() -> tuple[bool, str]:
    client: Redis = Redis.from_url(get_settings().REDIS_URL)
    try:
        await client.ping()
        return True, "ok"
    except Exception as exc:
        return False, type(exc).__name__
    finally:
        await client.aclose()


@router.get("/readyz")
async def readyz() -> JSONResponse:
    db_ok, db_detail = await _check_db()
    redis_ok, redis_detail = await _check_redis()
    body: dict[str, Any] = {
        "status": "ok" if db_ok and redis_ok else "unavailable",
        "db": db_detail,
        "redis": redis_detail,
    }
    return JSONResponse(body, status_code=200 if db_ok and redis_ok else 503)
