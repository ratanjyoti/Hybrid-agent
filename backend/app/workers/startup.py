"""Work done once when a worker starts: make the upload folder writable for the api, and remove orphan sandbox
containers (plan section 6)."""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import select

from app.core import keystore
from app.core.logging import get_logger
from app.core.settings import get_settings
from app.db.models import Session
from app.db.session import get_sessionmaker
from app.llm import claude
from app.llm.budget import DbSpendGuard
from app.llm.client import set_spend_guard
from app.registry.registry import get_registry
from app.sandbox.manager import get_manager

log = get_logger(__name__)


async def live_session_ids() -> set[str]:
    async with get_sessionmaker()() as db:
        rows = await db.execute(select(Session.id))
        return {r[0] for r in rows}


async def load_saved_keys() -> None:
    async with get_sessionmaker()() as db:
        await keystore.refresh(db)


async def warm_up_claude() -> None:
    """Load the Claude SDK in a thread when a Claude endpoint without LiteLLM has its key (ADR 0054), also a key saved
    on the Settings page."""
    try:
        await load_saved_keys()
    except Exception as exc:  # the first call loads the SDK then, still off the event loop
        log.warning("worker.keys_not_loaded", error_type=type(exc).__name__)
    registry = get_registry()
    if any(ep.client == "anthropic" and registry.has_key(ep) for _, _, ep in registry.all_endpoints()):
        claude.warm_up()


APP_UID = 1000  # the `app` user of the backend image, which runs the api


def ensure_upload_dir(path: Path, uid: int = APP_UID) -> bool:
    """The api (user `app`) writes uploaded zips to this shared volume. A volume first created by a container whose
    image had no such folder is owned by root, and every zip upload then fails with a permission error. The worker
    runs as root, so it hands the folder to the api's user. Returns True when it changed the owner."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return False
    path.mkdir(parents=True, exist_ok=True)
    st = path.stat()
    if st.st_uid == uid:
        return False
    os.chown(path, uid, uid)
    path.chmod(0o755)
    return True


async def on_worker_start() -> None:
    set_spend_guard(DbSpendGuard())  # no paid call once a budget is used up (ADR 0054)
    await warm_up_claude()
    try:
        if ensure_upload_dir(Path(get_settings().UPLOAD_DIR)):
            log.info("worker.upload_dir_fixed")
    except OSError as exc:
        log.warning("worker.upload_dir_failed", error_type=type(exc).__name__)
    manager = get_manager()
    if not await manager.ping():
        log.warning("worker.docker_unavailable")
        return
    try:
        removed = await manager.janitor(await live_session_ids())
        log.info("worker.sandbox_janitor", removed=len(removed))
    except Exception as exc:
        log.warning("worker.sandbox_janitor_failed", error_type=type(exc).__name__)
