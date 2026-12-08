"""Job handlers by kind. Handlers are registered from their modules to keep imports light."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.core.logging import get_logger
from app.db.models import Project
from app.db.session import get_sessionmaker
from app.jobs.queue import ClaimedJob

log = get_logger(__name__)


class JobCancelled(Exception):
    """Raised by a handler when its work was cancelled by the user."""


Handler = Callable[[ClaimedJob], Awaitable[None]]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return register


@handler("import_project")
async def import_project_stub(job: ClaimedJob) -> None:
    """Replaced by the sandbox import in M2."""
    async with get_sessionmaker()() as db:
        project = await db.get(Project, job.payload["project_id"])
        if project is not None:
            project.status = "ready"
            await db.commit()


@handler("delete_project_volume")
async def delete_project_volume_stub(job: ClaimedJob) -> None:
    log.info("project.volume_delete_skipped", volume=job.payload.get("volume"))
