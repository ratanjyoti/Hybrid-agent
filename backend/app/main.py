"""FastAPI application entry point."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse

from app.api import (
    app_settings,
    auth,
    evals,
    health,
    internal,
    keys,
    models,
    plans,
    projects,
    sessions,
    usage,
    workspace,
)
from app.api.deps import DB, SettingsDep, current_user
from app.api.middleware import RequestContextMiddleware
from app.core.bootstrap import ensure_admin
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging, get_logger
from app.core.redis import close_redis
from app.core.settings import get_settings
from app.db.session import get_engine, get_sessionmaker

log = get_logger(__name__)

OPENAPI_URL = "/api/v1/openapi.json"
DOCS_URL = "/api/v1/docs"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    settings.validate_startup()
    async with get_sessionmaker()() as db:
        await ensure_admin(db, settings)
    log.info("api.start", llm_mode=settings.LLM_MODE, auth_mode=settings.AUTH_MODE)
    stop = asyncio.Event()
    worker = asyncio.create_task(_worker(stop)) if settings.WORKER_IN_API else None
    yield
    if worker is not None:
        stop.set()
        await asyncio.gather(worker, return_exceptions=True)
    await close_redis()
    await get_engine().dispose()
    log.info("api.stop")


async def _worker(stop: asyncio.Event) -> None:
    """The worker inside this process (ADR 0048). When it ends by itself, so does the server, and the host starts both
    again: a website whose agent never answers is worse than a short break."""
    from app.workers.main import run_worker

    try:
        await run_worker(stop)
    except Exception as exc:
        log.exception("api.worker_failed", error_type=type(exc).__name__)
    if not stop.is_set():
        os.kill(os.getpid(), signal.SIGTERM)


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
    api.include_router(app_settings.router)
    api.include_router(internal.router)
    return api


async def docs_access(request: Request, db: DB, settings: SettingsDep) -> None:
    """The API schema and docs page. A request that came through a proxy (it has X-Forwarded-For: Vercel, the tunnel,
    Caddy) must be signed in, so the internet does not get the map of the API (QA AUTH-SECURITY-05). A direct request
    (`npm run gen:api` against http://api:8000, tests in-process) still gets them without a cookie (ADR 0040)."""
    if "x-forwarded-for" in request.headers:
        await current_user(request, db, settings)


def add_docs_routes(app: FastAPI) -> None:
    @app.get(OPENAPI_URL, include_in_schema=False, dependencies=[Depends(docs_access)])
    async def openapi_schema() -> JSONResponse:
        return JSONResponse(app.openapi())

    @app.get(DOCS_URL, include_in_schema=False, dependencies=[Depends(docs_access)])
    async def swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(openapi_url=OPENAPI_URL, title=f"{app.title} - docs")


def create_app() -> FastAPI:
    # FastAPI's own schema and docs routes take no dependency: add_docs_routes serves both with the access check.
    app = FastAPI(
        title="Coding Agent API",
        version="0.1.0",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(build_api_router())
    add_docs_routes(app)
    return app


app = create_app()
