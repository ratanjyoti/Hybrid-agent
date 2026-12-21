"""Test configuration.

Unit tests need nothing. Integration tests (marker `integration`) use the compose Postgres with a separate database
`<db>_test` (created and migrated once per run with Alembic) and Redis db 15. They are skipped when the database is not
reachable. Tests never call paid models: LLM_MODE is forced to `fake`.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

# Configure the environment before anything imports app settings.
_base_url = os.environ.get(
    "DATABASE_URL", "postgresql+asyncpg://coding_agent:coding_agent@db:5432/coding_agent"
)
_prefix, _, _dbname = _base_url.rpartition("/")
TEST_DB_NAME = (_dbname.split("?")[0] or "coding_agent") + "_test"
TEST_DB_URL = f"{_prefix}/{TEST_DB_NAME}"
ADMIN_URL = f"{_prefix}/postgres"
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["REDIS_URL"] = os.environ.get("REDIS_URL", "redis://redis:6379/0").rsplit("/", 1)[0] + "/15"
os.environ["LLM_MODE"] = "fake"
os.environ["LIVE_LLM_TESTS"] = os.environ.get("LIVE_LLM_TESTS", "0")
os.environ.setdefault("APP_SECRET_KEY", "test-secret-key-test-secret-key-0123456789")
os.environ["ADMIN_EMAIL"] = "admin@example.com"
os.environ["ADMIN_PASSWORD"] = "correct horse battery staple"
os.environ["AUTH_MODE"] = "password"
os.environ["APP_PORT"] = "3400"
os.environ["APP_ORIGIN"] = ""
os.environ["SSE_LONG_POLL_S"] = "0"  # one open stream; long-poll tests pass the limit themselves
os.environ["COOKIE_SECURE"] = "false"
os.environ["UPLOAD_DIR"] = "/tmp/ca-test-uploads"
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = (
    "True"  # never fetch LiteLLM's price table from the network in tests
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "http://localhost:3400"

_db_state: dict[str, bool] = {}


async def _prepare_test_db() -> bool:
    import asyncpg

    dsn = ADMIN_URL.replace("postgresql+asyncpg://", "postgresql://")
    try:
        conn = await asyncpg.connect(dsn, timeout=5)
    except Exception:
        return False
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=$1 AND pid<>pg_backend_pid()",
            TEST_DB_NAME,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}"')
        await conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
    finally:
        await conn.close()
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env={**os.environ, "DATABASE_URL": TEST_DB_URL},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic upgrade head failed on an empty database:\n{result.stderr}")
    return True


def db_available() -> bool:
    if "ok" not in _db_state:
        _db_state["ok"] = asyncio.run(_prepare_test_db())
    return _db_state["ok"]


def docker_available() -> bool:
    if "docker" not in _db_state:
        try:
            import docker

            client = docker.from_env(timeout=10)
            client.ping()
            client.images.get(os.environ.get("SANDBOX_IMAGE", "coding-agent-sandbox:latest"))
            _db_state["docker"] = True
        except Exception:
            _db_state["docker"] = False
    return _db_state["docker"]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    needs_docker = [i for i in items if i.get_closest_marker("docker")]
    if needs_docker and not docker_available():
        skip = pytest.mark.skip(
            reason="Docker socket or sandbox image not available (run in the worker service)"
        )
        for item in needs_docker:
            item.add_marker(skip)
    needs_db = [i for i in items if i.get_closest_marker("integration")]
    if not needs_db:
        return
    if not db_available():
        skip = pytest.mark.skip(reason="database not reachable (run inside docker compose)")
        for item in needs_db:
            item.add_marker(skip)


TABLES = (
    "eval_results, eval_runs, model_health, jobs, events, approvals, escalations, routing_decisions, verifications, "
    "tool_calls, llm_calls, runs, tasks, plans, messages, sessions, projects, users, settings"
)


@pytest.fixture
async def db_clean() -> AsyncIterator[None]:
    from sqlalchemy import text

    from app.core.redis import get_redis
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as db:
        await db.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        await db.commit()
    await get_redis().flushdb()
    yield


@pytest.fixture
async def db(db_clean: None) -> AsyncIterator[object]:
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as session:
        yield session


@pytest.fixture
async def admin(db_clean: None) -> object:
    from app.core.bootstrap import ensure_admin
    from app.core.settings import get_settings
    from app.db.session import get_sessionmaker

    async with get_sessionmaker()() as session:
        return await ensure_admin(session, get_settings())


@pytest.fixture
async def client(admin: object) -> AsyncIterator[object]:
    import httpx

    from app.main import create_app

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost:3400", headers={"Origin": ORIGIN}
    ) as c:
        yield c


@pytest.fixture
async def auth_client(client: object) -> object:
    import httpx

    assert isinstance(client, httpx.AsyncClient)
    r = await client.post(
        "/api/v1/auth/login", json={"email": "admin@example.com", "password": "correct horse battery staple"}
    )
    assert r.status_code == 200, r.text
    return client


@pytest.fixture(autouse=True, scope="session")
def _sandbox_backend() -> None:
    """TEST_SANDBOX=vercel: get_manager() gives the hosted backend on local Docker (tests/support/docker_vercel.py)."""
    if os.environ.get("TEST_SANDBOX") == "vercel":
        from app.sandbox import manager
        from tests.support.docker_vercel import make_manager

        manager._manager = make_manager()
