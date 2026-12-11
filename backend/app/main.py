"""FastAPI application entry point."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from app.api import auth, evals, health, keys, models, plans, projects, sessions, usage, workspace
from app.api.middleware import RequestContextMiddleware
from app.core.bootstrap import ensure_admin
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging, get_logger
from app.core.redis import close_redis
from app.core.settings import get_settings
from app.db.session import get_engine, get_sessionmaker

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    settings.validate_startup()
    async with get_sessionmaker()() as db:
        await ensure_admin(db, settings)
    log.info("api.start", llm_mode=settings.LLM_MODE, auth_mode=settings.AUTH_MODE)
    yield
    await close_redis()
    await get_engine().dispose()
    log.info("api.stop")


def build_api_router() -> APIRouter:
    api = APIRouter(prefix="/api/v1")
    api.include_router(health.router)
    api.include_router(auth.router)
    api.include_router(projects.router)
    api.include_router(sessions.router)
    api.include_router(workspace.router)
    api.include_router(plans.router)
    api.include_router(models.router)
    api.include_router(usage.router)
    api.include_router(evals.router)
    api.include_router(keys.router)
    return api


def create_app() -> FastAPI:
    app = FastAPI(
        title="Coding Agent API",
        version="0.1.0",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(build_api_router())
    return app


app = create_app()
