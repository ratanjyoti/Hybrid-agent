"""How much of Vercel's free allowance the hosted sandboxes use, and who uses it (ADR 0049)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.settings import Settings
from app.db.models import Project, SandboxRun, User
from app.db.session import get_sessionmaker
from app.sandbox.manager import SandboxError

# Vercel counts from one billing day to the next, at most 31 days. When any 31 days stay below the limit, so does each
# of its months.
WINDOW = timedelta(days=31)
DAY = timedelta(days=1)

SITE_USED_UP = (
    "This site has used up its free computing time for now. Your files are kept. Some of it comes back every day, "
    "so try again tomorrow."
)
YOURS_USED_UP = "You have used your computing time for today ({minutes:g} minutes). Your files are kept. Try again tomorrow."


@dataclass(frozen=True)
class Run:
    """One start of a sandbox, from its creation to its stop."""

    id: str
    owner: str | None  # None: not a visitor's (the template)
    started_at: datetime
    cpu_ms: int
    duration_ms: int
    memory_mb: int
    egress_bytes: int = 0


class Book:
    """The database side of HostedManager."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def owner(self, volume: str) -> str | None:
        async with get_sessionmaker()() as db:
            query = select(Project.owner_id).where(Project.volume_name == volume)
            return (await db.execute(query)).scalar_one_or_none()

    async def projects(self, owner: str) -> int:
        async with get_sessionmaker()() as db:
            query = select(func.count()).select_from(Project).where(Project.owner_id == owner)
            return int((await db.execute(query)).scalar_one())

    async def admins(self) -> set[str]:
        async with get_sessionmaker()() as db:
            return set((await db.execute(select(User.id).where(User.is_admin))).scalars())

    async def save(self, runs: list[Run]) -> None:
        """Figures only grow: a reading from inside a running sandbox and Vercel's own figure after its stop may come
        in any order."""
        if not runs:
            return
        async with get_sessionmaker()() as db:
            known = set((await db.execute(select(User.id))).scalars())
            rows = [
                {
                    "id": r.id,
                    "user_id": r.owner if r.owner in known else None,
                    "started_at": r.started_at,
                    "cpu_ms": r.cpu_ms,
                    "duration_ms": r.duration_ms,
                    "memory_mb": r.memory_mb,
                    "egress_bytes": r.egress_bytes,
                }
                for r in runs
            ]
            stmt = insert(SandboxRun).values(rows)
            grown: dict[str, Any] = {
                name: func.greatest(getattr(SandboxRun, name), getattr(stmt.excluded, name))
                for name in ("cpu_ms", "duration_ms", "egress_bytes")
            }
            await db.execute(stmt.on_conflict_do_update(index_elements=[SandboxRun.id], set_=grown))
            await db.commit()

    async def check(self, owner: str) -> None:
        """Refuse a sandbox when the site's month is used up, or the day of this visitor (the admin has no day limit)."""
        s = self.settings
        now = datetime.now(UTC)
        async with get_sessionmaker()() as db:
            site = select(
                func.coalesce(func.sum(SandboxRun.cpu_ms), 0),
                func.coalesce(func.sum(SandboxRun.duration_ms * SandboxRun.memory_mb), 0),
                func.coalesce(func.sum(SandboxRun.egress_bytes), 0),
                func.count(),
            ).where(SandboxRun.started_at > now - WINDOW)
            cpu, memory, egress, starts = (await db.execute(site)).one()
            used = (
                (float(cpu) / 3.6e6, s.SANDBOX_MONTH_CPU_HOURS),
                (float(memory) / 3.6e6 / 1024, s.SANDBOX_MONTH_GB_HOURS),
                (float(egress) / 1e9, s.SANDBOX_MONTH_EGRESS_GB),
                (float(starts), s.SANDBOX_MONTH_STARTS),
            )
            if any(limit and amount >= limit for amount, limit in used):
                raise SandboxError("compute_limit", SITE_USED_UP)
            minutes = s.USER_DAY_CPU_MINUTES
            if not minutes:
                return
            own = select(func.coalesce(func.sum(SandboxRun.cpu_ms), 0)).where(
                SandboxRun.user_id == owner, SandboxRun.started_at > now - DAY
            )
            if float((await db.execute(own)).scalar_one()) < minutes * 60_000:
                return
            admin = (await db.execute(select(User.is_admin).where(User.id == owner))).scalar_one_or_none()
        if not admin:
            raise SandboxError("compute_limit", YOURS_USED_UP.format(minutes=minutes))
