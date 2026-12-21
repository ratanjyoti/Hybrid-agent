"""Public deployment (ADR 0047): settings, upload hand-off, budget messages, and how visitors' sandboxes are made."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import docker.errors
import httpx
import pytest

from app import rpc
from app.api.projects import prune_uploads
from app.core.errors import AppError
from app.core.security import create_token, create_upload_token, decode_token, upload_token_valid
from app.core.settings import Settings, async_database_url, get_settings
from app.llm.budget import BudgetReached, BudgetStatus
from app.sandbox import manager as mgr
from app.sandbox.manager import SandboxError, SandboxManager
from app.workers.uploads import local_zip

PID = "01JZZZZZZZZZZZZZZZZZZZZZZZ"
SECRET = "x" * 40
EGRESS = {"SANDBOX_EGRESS_NETWORK": "sbx-net", "SANDBOX_EGRESS_PROXY": "http://egress:3128"}


# ---------------------------------------------------------------------- settings
@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgresql://u:p@h/db", "postgresql+asyncpg://u:p@h/db"),
        ("postgres://u:p@h:5432/db?sslmode=require", "postgresql+asyncpg://u:p@h:5432/db?ssl=require"),
        ("postgresql+asyncpg://u:p%40x@h/db?ssl=require", "postgresql+asyncpg://u:p%40x@h/db?ssl=require"),
        ("sqlite://", "sqlite://"),
        (  # as copied from Neon: its pooler breaks prepared statements, so use the database itself
            "postgresql://u:p@ep-x-pooler.c-3.us-west-2.aws.neon.tech/db?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:p@ep-x.c-3.us-west-2.aws.neon.tech/db?ssl=require",
        ),
    ],
)
def test_database_urls_from_a_host_work_with_asyncpg(given: str, expected: str) -> None:
    assert async_database_url(given) == expected
    assert expected == Settings(DATABASE_URL=given).DATABASE_URL


def test_a_worker_refuses_visitors_without_an_isolated_network() -> None:
    with pytest.raises(RuntimeError, match="SIGNUP_ENABLED needs SANDBOX_EGRESS_NETWORK"):
        Settings(SIGNUP_ENABLED=True).validate_worker()
    with pytest.raises(RuntimeError, match="together"):
        Settings(SANDBOX_EGRESS_NETWORK="n").validate_worker()
    Settings(SIGNUP_ENABLED=True, **EGRESS).validate_worker()
    Settings().validate_worker()


def test_hosted_sandboxes_need_a_key_and_no_network_of_ours() -> None:
    keys = {"VERCEL_TOKEN": "t", "VERCEL_TEAM_ID": "team", "VERCEL_PROJECT_ID": "prj"}
    for missing in keys:
        some = {k: v for k, v in keys.items() if k != missing}
        with pytest.raises(RuntimeError, match="needs VERCEL_TOKEN, VERCEL_TEAM_ID and VERCEL_PROJECT_ID"):
            Settings(SIGNUP_ENABLED=True, SANDBOX_BACKEND="vercel", **some).validate_worker()
    Settings(SIGNUP_ENABLED=True, SANDBOX_BACKEND="vercel", **keys).validate_worker()


def test_the_api_checks_the_workers_settings_when_it_runs_the_worker() -> None:
    s: dict[str, Any] = {
        "APP_SECRET_KEY": SECRET,
        "ADMIN_PASSWORD": "a long password",
        "SIGNUP_ENABLED": True,
    }
    Settings(**s).validate_startup()
    with pytest.raises(RuntimeError, match="SIGNUP_ENABLED needs SANDBOX_EGRESS_NETWORK"):
        Settings(**s, WORKER_IN_API=True).validate_startup()


def test_sign_up_needs_password_mode() -> None:
    s = Settings(AUTH_MODE="none", SIGNUP_ENABLED=True, APP_SECRET_KEY=SECRET)
    with pytest.raises(RuntimeError, match="AUTH_MODE=password"):
        s.validate_startup()


# ---------------------------------------------------------------------- uploads
def test_upload_tokens_open_one_upload_and_sign_nobody_in() -> None:
    s = Settings(APP_SECRET_KEY=SECRET)
    token = create_upload_token(s, PID)
    assert upload_token_valid(s, token, PID)
    assert not upload_token_valid(s, token, PID[:-1] + "0")
    assert not upload_token_valid(Settings(APP_SECRET_KEY="y" * 40), token, PID)
    assert not upload_token_valid(s, create_token(s, PID), PID)  # a sign-in cookie is not an upload token
    assert "sub" not in (decode_token(s, token) or {})


def _remote(tmp_path: Path, **kw: Any) -> Settings:
    return Settings(
        APP_SECRET_KEY=SECRET, UPLOAD_DIR=tmp_path, UPLOAD_SOURCE_URL="https://app.example/", **kw
    )


async def test_a_remote_worker_fetches_the_zip(tmp_path: Path) -> None:
    s = _remote(tmp_path)

    def answer(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == f"https://app.example/api/v1/internal/uploads/{PID}"
        assert upload_token_valid(s, req.headers["authorization"].removeprefix("Bearer "), PID)
        return httpx.Response(200, content=b"PK-zip")

    path = await local_zip(PID, "/not/here.zip", s, httpx.MockTransport(answer))
    assert Path(path) == tmp_path / f"{PID}.zip" and Path(path).read_bytes() == b"PK-zip"


@pytest.mark.parametrize(
    ("status", "body", "raises"),
    [(404, b"", "upload_missing"), (200, b"x" * (1024 * 1024 + 1), "too_large"), (503, b"", None)],
)
async def test_a_failed_fetch_leaves_no_file(
    tmp_path: Path, status: int, body: bytes, raises: str | None
) -> None:
    s = _remote(tmp_path, MAX_UPLOAD_MB=1)
    transport = httpx.MockTransport(lambda _r: httpx.Response(status, content=body))
    # A server problem is not a SandboxError, so the queue tries the import again.
    with pytest.raises(SandboxError if raises else httpx.HTTPStatusError) as err:
        await local_zip(PID, None, s, transport)
    if raises:
        assert err.value.code == raises  # type: ignore[attr-defined]
    assert not list(tmp_path.iterdir())


async def test_a_worker_beside_the_api_uses_the_shared_folder(tmp_path: Path) -> None:
    f = tmp_path / "a.zip"
    f.write_bytes(b"PK")
    assert await local_zip(PID, str(f), Settings(UPLOAD_DIR=tmp_path)) == str(f)
    with pytest.raises(SandboxError, match="upload it again"):
        await local_zip(PID, str(tmp_path / "gone.zip"), Settings(UPLOAD_DIR=tmp_path))


def test_old_uploads_are_dropped_first(tmp_path: Path) -> None:
    import os

    for i, name in enumerate(("old", "mid", "new")):
        f = tmp_path / f"{name}.zip"
        f.write_bytes(b"x" * 600_000)
        os.utime(f, (1000 + i, 1000 + i))
    prune_uploads(tmp_path, 0)
    assert len(list(tmp_path.iterdir())) == 3
    prune_uploads(tmp_path, 1)
    assert [f.name for f in tmp_path.iterdir()] == ["new.zip"]


# ---------------------------------------------------------------------- budget messages
def test_visitors_are_not_told_to_edit_env() -> None:
    spent = {"limit_usd": Decimal("1.00"), "spent_usd": Decimal("1.02")}
    own = str(BudgetReached(BudgetStatus("user", **spent, visitor=True)))
    assert own == "Your monthly limit of $1.00 is used up (spent $1.02). It starts again next month."
    assert "Start a new session" in str(BudgetReached(BudgetStatus("session", **spent, visitor=True)))
    for name in ("run", "task", "session", "month"):
        assert ".env" not in str(BudgetReached(BudgetStatus(name, **spent, visitor=True)))
    assert "raise MONTHLY_BUDGET_USD in .env" in str(BudgetReached(BudgetStatus("month", **spent)))


# ---------------------------------------------------------------------- sandboxes
def _kwargs(m: SandboxManager, network: str | None) -> dict[str, Any]:
    labels = {"ca.project": PID, "ca.session": "s"}
    return m._create_kwargs(name="n", volume="v", workdir="/workspace", labels=labels, network=network)


def test_every_network_but_none_becomes_the_isolated_one() -> None:
    m = SandboxManager(Settings(**EGRESS))
    for asked in (None, "bridge", "host"):
        kw = _kwargs(m, asked)
        assert kw["network_mode"] == "sbx-net"
        assert kw["environment"]["https_proxy"] == kw["environment"]["HTTP_PROXY"] == "http://egress:3128"
        assert "127.0.0.1" in kw["environment"]["NO_PROXY"]
    off = _kwargs(m, "none")
    assert off["network_mode"] == "none" and "https_proxy" not in off["environment"]
    plain = _kwargs(SandboxManager(Settings()), None)
    assert plain["network_mode"] == "bridge" and "https_proxy" not in plain["environment"]


@pytest.fixture
def other_prefix(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("SANDBOX_PREFIX", "ca-render")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def test_a_second_worker_names_and_labels_its_own_containers(other_prefix: None) -> None:
    assert mgr.session_container_name(PID) == "ca-render-sbx-zzzzzz"
    assert mgr.import_container_name("P", "O") == "ca-render-imp-p-o"
    labels = _kwargs(SandboxManager(), None)["labels"]
    # The local stack's janitor looks for `ca.kind`, so it never sees these.
    assert labels == {"ca-render.kind": "session", "ca-render.project": PID, "ca-render.session": "s"}


class DiskContainer:
    def __init__(self, name: str, du: bytes) -> None:
        self.name, self.du, self.status = name, du, "running"
        self.commands: list[list[str]] = []

    def exec_run(self, cmd: list[str], user: str) -> tuple[int, bytes]:
        self.commands.append(cmd)
        return 0, self.du

    def stop(self, timeout: int) -> None:
        self.status = "exited"


def _disk_manager(settings: Settings, *containers: DiskContainer) -> SandboxManager:
    by_name = {c.name: c for c in containers}

    def get(name: str) -> DiskContainer:
        if name not in by_name:
            raise docker.errors.NotFound("gone")
        return by_name[name]

    m = SandboxManager(settings, client=SimpleNamespace(containers=SimpleNamespace(get=get), api=None))  # type: ignore[arg-type]
    m._last_used = dict.fromkeys([*by_name, "removed"], 0.0)
    return m


async def test_a_project_over_the_limit_is_stopped_and_stays_stopped() -> None:
    small = DiskContainer("small", b"90\t/workspace\n10\t/home/agent\n100\ttotal\n")
    big = DiskContainer("big", b"2100\t/workspace\n2100\ttotal\n")
    stuck = DiskContainer("stuck", b"fork: retry: Resource temporarily unavailable")
    m = _disk_manager(Settings(SANDBOX_MAX_PROJECT_MB=2000), small, big, stuck)
    assert await m.enforce_disk() == ["big", "stuck"]
    assert small.status == "running" and small.commands[0][0] == "/usr/bin/du"
    with pytest.raises(SandboxError, match="uses 2100 MB; the limit is 2000 MB") as err:
        m._exec_create(big, ["true"])  # type: ignore[arg-type]
    assert err.value.code == "project_too_large"
    m._check_room("stuck")  # stopped, but it may start again
    assert await m.enforce_disk() == [] and len(small.commands) == 1  # measured at most every 30 s


class ListedContainer(DiskContainer):
    labels: ClassVar[dict[str, str]] = {"ca.kind": "session"}

    def start(self) -> None:
        self.status = "running"

    def reload(self) -> None: ...


async def test_only_so_many_sandboxes_run_at_once() -> None:
    all_of_them = {n: ListedContainer(n, b"") for n in ("a", "b", "c")}
    all_of_them["c"].status = "exited"

    def running(filters: dict[str, str]) -> list[ListedContainer]:
        assert filters == {"label": "ca.kind=session"}
        return [c for c in all_of_them.values() if c.status == "running"]

    client = SimpleNamespace(containers=SimpleNamespace(get=all_of_them.__getitem__, list=running))
    m = SandboxManager(Settings(SANDBOX_MAX_RUNNING=2), client=client)  # type: ignore[arg-type]
    m._last_used = {"a": 20.0, "b": 10.0}
    await m.ensure_container("a", volume="v")  # already running: nobody has to stop
    assert [c.name for c in running({"label": "ca.kind=session"})] == ["a", "b"]
    await m.ensure_container("c", volume="v")  # b was unused the longest
    assert [c.name for c in running({"label": "ca.kind=session"})] == ["a", "c"]
    m._running = {n: SimpleNamespace(container=all_of_them[n]) for n in ("a", "c")}  # type: ignore[misc]
    with pytest.raises(SandboxError, match="Too many sessions") as err:
        await m.ensure_container("b", volume="v")
    assert err.value.code == "all_busy" and all_of_them["b"].status == "exited"
    m._make_room("import-1", {"ca.kind": "import"})  # imports are short and do not count


async def test_a_nearly_full_drive_stops_every_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    free = 5 * mgr.GB
    monkeypatch.setattr(mgr.shutil, "disk_usage", lambda _p: SimpleNamespace(free=free))
    a, b = DiskContainer("a", b""), DiskContainer("b", b"")
    m = _disk_manager(Settings(HOST_MIN_FREE_GB=10, HOST_DISK_PATH=tmp_path), a, b)
    assert await m.enforce_disk() == ["a", "b"]
    with pytest.raises(SandboxError, match="almost no disk space"):
        await m.ensure_container("a", volume="v")
    free = 50 * mgr.GB
    m._check_room("a")  # room again: nothing stays blocked


# ---------------------------------------------------------------------- requests to the worker
class SlowRedis:
    """Like redis-py: a wait longer than its socket timeout is an error, not "no answer yet"."""

    def __init__(self, answers_after: int | None) -> None:
        self.waits: list[float] = []
        self.answers_after = answers_after

    async def lpush(self, _key: str, _body: str) -> None: ...

    async def blpop(self, keys: list[str], timeout: float) -> tuple[str, str] | None:
        assert 0 < timeout < 5, "redis-py would raise TimeoutError"
        self.waits.append(timeout)
        return (keys[0], '{"ok": true, "result": 7}') if len(self.waits) == self.answers_after else None


async def test_a_slow_answer_from_the_worker_is_waited_for() -> None:
    redis = SlowRedis(answers_after=4)
    assert await rpc.call(redis, "push", {}, timeout_s=60) == 7
    assert redis.waits == [rpc.BLOCK_S] * 4


async def test_no_answer_is_worker_unavailable_and_not_a_server_error() -> None:
    with pytest.raises(AppError) as err:
        await rpc.call(SlowRedis(answers_after=None), "files", {}, timeout_s=0.05)
    assert err.value.status == 503 and err.value.code == "worker_unavailable"
