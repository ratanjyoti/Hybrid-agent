"""What the hosted sandboxes used, and the limits on it (ADR 0049). Database only: no sandbox, no worker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.core.settings import Settings
from app.db.models import Project, SandboxRun, User
from app.sandbox.hosted_usage import SITE_USED_UP, Book, Run
from app.sandbox.manager import SandboxError

pytestmark = pytest.mark.integration

MINUTE = 60_000
HOUR = 60 * MINUTE


def _run(owner: str | None, *, ago: timedelta = timedelta(0), cpu_ms: int = 0, **figures: int) -> Run:
    values = {"duration_ms": 0, "memory_mb": 2048, **figures}
    return Run(id=new_id(), owner=owner, started_at=datetime.now(UTC) - ago, cpu_ms=cpu_ms, **values)


async def _visitor(db: AsyncSession, name: str) -> str:
    user = User(email=f"{name}@example.com", password_hash="x")
    db.add(user)
    await db.commit()
    return user.id


async def _refused(book: Book, owner: str) -> str | None:
    try:
        await book.check(owner)
    except SandboxError as exc:
        assert exc.code == "compute_limit"
        return str(exc)
    return None


async def test_figures_only_grow_and_outlive_the_person(db: AsyncSession, admin: User) -> None:
    book = Book(Settings())
    visitor = await _visitor(db, "ann")
    run = _run(visitor, cpu_ms=900, duration_ms=50_000, egress_bytes=10)
    nobody = _run("01NOBODYNOBODYNOBODYNOBODY", cpu_ms=5)
    await book.save([])
    await book.save([run, nobody, _run(None)])
    # Vercel's figure after the stop, and then an older reading that comes late.
    await book.save([Run(run.id, visitor, run.started_at, 1200, 60_000, 2048, 5)])
    await book.save([Run(run.id, visitor, run.started_at, 1000, 40_000, 2048, 7)])

    row = await db.get(SandboxRun, run.id)
    assert row is not None
    assert (row.user_id, row.cpu_ms, row.duration_ms, row.egress_bytes) == (visitor, 1200, 60_000, 10)
    assert (await db.get_one(SandboxRun, nobody.id)).user_id is None

    await db.execute(delete(User).where(User.id == visitor))
    await db.commit()
    db.expire_all()
    rows = {r.id: r for r in (await db.execute(select(SandboxRun))).scalars()}
    assert len(rows) == 3 and rows[run.id].user_id is None and rows[run.id].cpu_ms == 1200


async def test_a_visitor_has_a_limit_a_day_and_the_admin_has_none(db: AsyncSession, admin: User) -> None:
    book = Book(Settings(USER_DAY_CPU_MINUTES=6))
    ann, ben = await _visitor(db, "ann"), await _visitor(db, "ben")
    await book.save([_run(ann, cpu_ms=4 * MINUTE), _run(ann, ago=timedelta(hours=25), cpu_ms=50 * MINUTE)])
    assert await _refused(book, ann) is None
    await book.save(
        [_run(ann, ago=timedelta(hours=23), cpu_ms=2 * MINUTE), _run(admin.id, cpu_ms=30 * MINUTE)]
    )
    assert "6 minutes" in (await _refused(book, ann) or "")
    assert await _refused(book, ben) is None and await _refused(book, admin.id) is None
    assert await _refused(Book(Settings(USER_DAY_CPU_MINUTES=0)), ann) is None


@pytest.mark.parametrize(
    "figures",
    [
        {"cpu_ms": 2 * HOUR},
        {"duration_ms": 85 * HOUR},  # with 2 GB: 170 GB-hours
        {"egress_bytes": 8 * 10**9},
        {"starts": 5},
    ],
)
async def test_the_site_stops_below_vercels_limits(
    db: AsyncSession, admin: User, figures: dict[str, int]
) -> None:
    book = Book(Settings(SANDBOX_MONTH_STARTS=10))
    starts = figures.pop("starts", 1)

    def half(ago: timedelta) -> list[Run]:
        return [_run(None, ago=ago, **figures) for _ in range(starts)]

    await book.save(half(timedelta(days=32)))
    await book.save(half(timedelta(days=30)))
    assert await _refused(book, admin.id) is None  # half of the month's allowance is left
    await book.save(half(timedelta(0)))
    assert await _refused(book, admin.id) == SITE_USED_UP  # the admin too: Vercel would stop everybody


async def test_who_owns_what(db: AsyncSession, admin: User) -> None:
    book = Book(Settings())
    ann = await _visitor(db, "ann")
    for name in ("one", "two"):
        db.add(Project(owner_id=ann, name=name, source_type="empty", volume_name=f"ca-{name}"))
    await db.commit()
    assert (await book.owner("ca-one"), await book.owner("ca-three")) == (ann, None)
    assert (await book.projects(ann), await book.projects(admin.id)) == (2, 0)
    assert await book.admins() == {admin.id}
