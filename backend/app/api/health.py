"""Health endpoints. They never call models (NFR-9)."""

# Checks whether the backend is working
# backend server and PostgreSQL and Redis are available
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text

from app.core.settings import get_settings
from app.db.session import get_engine

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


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
