"""HostedManager against a scripted Vercel (ADR 0049): when a drive and a sandbox are made, kept and ended, what commands
get, and what stops at a limit. The same manager runs real commands in tests/support/docker_vercel.py."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from app.core.settings import BACKEND_DIR, Settings, async_database_url, get_settings
from app.sandbox import hosted, manager
from app.sandbox.hosted import BASE_ENV, DRIVE_BYTES, HostedManager, allowed_domains
from app.sandbox.hosted_usage import Run
from app.sandbox.manager import SandboxError, volume_name
from app.sandbox.workspace import Workspace
from tests.support.docker_vercel import STOPPED, Reader, VercelError

Script = Callable[["Command"], Any]
KEYS = {"VERCEL_TOKEN": "t", "VERCEL_TEAM_ID": "team", "VERCEL_PROJECT_ID": "prj"}


class Command:
    """A command that was started. The script decides what it prints and returns."""

    def __init__(self, box: Box, argv: list[str], o: dict[str, Any]) -> None:
        self.box, self.argv, self.o = box, argv, o
        self.stdout, self.stderr = Reader(), Reader()
        self.sent: list[bytes] = []
        self.stdin: Any = SimpleNamespace(send=self._send, aclose=self._close) if o.get("stdin") else None
        self.input_ended = asyncio.Event()
        self.killed = asyncio.Event()
        self.lost: Exception | None = None
        self.task = asyncio.ensure_future(self._run())

    async def _send(self, data: bytes) -> None:
        self.sent.append(data)

    async def _close(self) -> None:
        self.input_ended.set()

    async def _run(self) -> int:
        try:
            return int(await self.box.world.script(self))
        finally:
            for reader in (self.stdout, self.stderr):
                reader.queue.put_nowait(None)

    def print(self, text: str, stream: str = "stdout") -> None:
        getattr(self, stream).queue.put_nowait(text.encode())

    async def wait(self) -> int:
        await asyncio.wait({self.task})
        if self.lost and self.task.cancelled():
            raise self.lost
        return self.task.result()


class Box:
    def __init__(self, world: World, name: str, drive: str) -> None:
        self.world, self.name, self.drive, self.id = world, name, drive, f"sbx_{name}"
        self.current_session = self
        self.commands: list[Command] = []

    async def create_command(self, command: str, args: list[str], **o: Any) -> Command:
        assert o["sudo"]
        if self.world.start_errors:
            raise self.world.start_errors.pop(0)
        if self.name not in self.world.boxes:
            raise VercelError(*STOPPED)
        made = Command(self, [command, *args], o)
        self.commands.append(made)
        self.world.ran.append(made)
        return made

    async def run_command(self, command: str, args: list[str], **o: Any) -> Any:
        self.world.log.append(("cpu", self.name))
        return SimpleNamespace(stdout=f"cpu  {self.world.ticks} 0 100 9000 50 0 0 0 0 0\n".encode())

    async def extend_execution_time_limit(self, seconds: int) -> None:
        self.world.log.append(("extend", self.name, seconds))
        if self.world.extend_error:
            raise self.world.extend_error

    async def destroy(self) -> None:
        self.world.log.append(("destroy", self.name))
        self.world.listed.pop(self.name)

    async def stop(self) -> None:
        self.world.log.append(("stop", self.name))
        self.world.boxes.pop(self.name, None)
        for command in self.commands:
            if not command.task.done():
                command.lost = VercelError(*STOPPED)
                command.task.cancel()


async def ok(_: Command) -> int:
    return 0


class World:
    """Stands for vercel.sandbox.SandboxClient: what exists at Vercel, and every request it got."""

    def __init__(self) -> None:
        self.boxes: dict[str, Box] = {}  # running
        self.listed: dict[str, Box] = {}  # and those that are stopped, with their figures
        self.made: list[tuple[str, dict[str, Any]]] = []
        self.drives: dict[str, float] = {}  # name: last use, in milliseconds
        self.log: list[tuple[Any, ...]] = []
        self.ran: list[Command] = []
        self.start_errors: list[Exception] = []
        self.fork_errors: list[Exception] = []
        self.extend_error: Exception | None = None
        self.ticks = 0
        self.script: Script = ok

    async def get_sandbox(self, *, name: str) -> Box:
        if name not in self.listed:
            raise VercelError(404, "not_found")
        return self.listed[name]

    async def query_sandboxes(self, *, query: Any, page_size: int) -> AsyncIterator[Box]:
        for name, box in list(self.listed.items()):
            if name.startswith(query.name_prefix):
                yield box

    async def fork_sandbox(self, *, name: str, mounts: dict[str, str], **o: Any) -> Box:
        if self.fork_errors:
            raise self.fork_errors.pop(0)
        ((path, drive),) = mounts.items()
        assert path == "/ca" and drive in self.drives
        if any(b.drive == drive for b in self.boxes.values()):
            raise VercelError(409, "drive_attached")
        self.boxes[name] = self.listed[name] = Box(self, name, drive)
        self.drives[drive] = time.time() * 1000
        self.made.append((name, o))
        return self.boxes[name]

    def _drive(self, name: str) -> Any:
        user = next((b.name for b in self.boxes.values() if b.drive == name), None)
        return SimpleNamespace(name=name, current_sandbox_name=user, updated_at=self.drives[name])

    async def get_drive(self, *, name_or_id: str) -> Any:
        if name_or_id not in self.drives:
            raise VercelError(404, "not_found")
        return self._drive(name_or_id)

    async def get_or_create_drive(self, *, name: str, region: str, max_size_bytes: int) -> tuple[Any, bool]:
        assert region == "pdx1" and max_size_bytes == DRIVE_BYTES
        self.drives[name] = time.time() * 1000
        return self._drive(name), True

    async def query_drives(self, *, page_size: int) -> AsyncIterator[Any]:
        for name in list(self.drives):
            yield self._drive(name)

    async def delete_drive(self, *, name: str) -> None:
        if name not in self.drives:
            raise VercelError(404, "not_found")
        if any(b.drive == name for b in self.boxes.values()):
            raise VercelError(409, "drive_attached")
        del self.drives[name]

    def did(self, what: str) -> list[tuple[Any, ...]]:
        return [entry for entry in self.log if entry[0] == what]

    def in_slots(self) -> list[Command]:
        return [c for c in self.ran if c.argv[0] == hosted.ENTER]


class FakeBook:
    """Project "PA1" belongs to visitor "OA", "PB1" to "OB"."""

    def __init__(self) -> None:
        self.gone: set[str] = set()  # projects without a row
        self.saved: list[Run] = []
        self.refuse: dict[str, SandboxError] = {}
        self.left = 1

    async def owner(self, volume: str) -> str | None:
        project = volume.removeprefix("ca_ws_").upper()
        return None if project in self.gone else "O" + project[1]

    async def projects(self, owner: str) -> int:
        return self.left

    async def admins(self) -> set[str]:
        return {"OADMIN"}

    async def save(self, runs: list[Run]) -> None:
        self.saved += runs

    async def check(self, owner: str) -> None:
        if owner in self.refuse:
            raise self.refuse[owner]


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    now = SimpleNamespace(t=1000.0)
    # Only the module's own clock: asyncio reads time.monotonic too, and would stand still with it.
    monkeypatch.setattr(hosted, "time", SimpleNamespace(monotonic=lambda: now.t, time=time.time))
    return now


def make(world: World, **settings: Any) -> HostedManager:
    s = Settings(SANDBOX_BACKEND="vercel", VERCEL_IDLE_S=300, **KEYS, **settings)
    m = HostedManager(s, client=world, book=FakeBook())  # type: ignore[arg-type]

    async def figures() -> list[dict[str, Any]]:
        return []

    m._figures = figures  # type: ignore[method-assign]
    return m


async def session(m: HostedManager, project: str = "PA1", sid: str = "S1", **o: Any) -> Any:
    await m.ensure_volume(project)
    return await m.ensure_session_container(project, sid, **o)


async def until(ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not ready():
            await asyncio.sleep(0.001)


# ---------------------------------------------------------------------- one drive and one closed sandbox per visitor
async def test_a_visitor_has_one_drive_and_one_closed_sandbox_for_all_projects(world: World) -> None:
    m = make(world)
    await session(m)
    await session(m, sid="S2")
    await session(m, "PA2")
    await session(m, "PB1")
    assert set(world.drives) == {"ca-oa", "ca-ob"} and len(world.made) == 2
    name, options = world.made[0]
    assert re.fullmatch(r"ca-oa-[a-z0-9]{8}", name) and options["source_sandbox"] == "coding-agent-template"
    assert options["persistent"] is False and options["execution_time_limit"] == 300
    allowed = set(options["network_policy"].allow)
    assert {"github.com", "*.github.com", "nodejs.org"} <= allowed and "*" not in allowed
    assert not options.get("ports")
    folders = [c.argv[1:] for c in world.ran if c.argv[:2] == [hosted.SLOT, "add"]]
    assert folders == [["add", volume_name(p)] for p in ("PA1", "PA2", "PB1")]


async def test_a_session_never_starts_on_an_empty_drive(world: World) -> None:
    m = make(world)
    c = await m.ensure_session_container("PA1", "S1")
    with pytest.raises(SandboxError) as err:  # no drive
        await m.exec(c, ["ls"])
    assert err.value.code == "sandbox_gone" and not world.made and not world.drives

    async def script(h: Command) -> int:  # what enter.sh does when the drive has other projects only
        if h.argv[0] == hosted.ENTER:
            h.print(hosted.NO_FILES + "\n", "stderr")
            return 125
        return 0

    await session(m, "PA2")
    world.script = script
    with pytest.raises(SandboxError) as err:
        await m.exec(c, ["ls"])
    assert err.value.code == "sandbox_gone"
    assert hosted.GONE in (await m.exec_stream(c, "ls")).stderr


async def test_a_project_without_an_owner_has_no_files(world: World) -> None:
    m = make(world)
    m.book.gone.add("PA1")  # type: ignore[attr-defined]
    with pytest.raises(SandboxError) as err:
        await m.ensure_volume("PA1")
    assert err.value.code == "sandbox_gone"
    m.set_owner("PA1", "OA")  # a project that is being made has no row yet
    await m.ensure_volume("PA1")
    assert set(world.drives) == {"ca-oa"}


async def test_a_restarted_server_ends_the_sandbox_that_still_has_the_drive(world: World) -> None:
    await session(make(world))
    old = next(iter(world.boxes))
    assert await make(world).janitor() == [old] and not world.boxes and not world.listed
    await session(make(world))
    old = next(iter(world.boxes))
    m = make(world)  # without the janitor: the new sandbox meets a drive that is taken
    await m.exec(await session(m), ["ls"])
    assert old not in world.boxes and len(world.boxes) == 1


async def test_all_drives_taken(world: World) -> None:
    m = make(world, VERCEL_MAX_DRIVES=3)
    now = time.time() * 1000
    week = 7 * 86_400_000
    world.drives = {"ca-oadmin": now - 9 * week, "ca-ox": now - week / 2, "other": now - 9 * week}
    with pytest.raises(SandboxError) as err:
        await session(m)
    assert err.value.code == "no_room" and len(world.drives) == 3
    world.drives |= {"ca-ox": now - 2 * week}
    await session(m)
    assert set(world.drives) == {"ca-oadmin", "other", "ca-oa"}  # never the admin's, nor one that is not ours


# ---------------------------------------------------------------------- commands
async def test_a_command_runs_in_its_sessions_slot_as_the_agent(world: World) -> None:
    m = make(world)
    c = await session(m, sid="S1", network="none")
    await m.exec(c, ["git", "status"], workdir="/workspace/repo", env={"X": "1"})
    run = world.ran[-1]
    volume, slot, _run, user, network, workdir = run.argv[1:7]
    assert (volume, slot, user, network) == (volume_name("PA1"), "s1", "agent", "none")
    assert (workdir, run.argv[7:]) == ("/workspace/repo", ["git", "status"])
    assert run.o["env"]["X"] == "1" and run.o["env"]["PIP_CACHE_DIR"] == "/tmp/.cache/pip"


async def test_a_command_with_a_token_runs_as_another_user_with_a_network(world: World) -> None:
    m = make(world)
    c = await session(m, network="none")
    await m.exec(c, ["git", "push"], env={"CA_GIT_TOKEN": "t"}, secret=True)
    run = world.ran[-1]
    assert (run.argv[2], *run.argv[4:6]) == ("push", "courier", "bridge")
    assert run.o["env"]["CA_GIT_TOKEN"] == "t" and not any("CA_GIT_TOKEN" in a for a in run.argv)


async def test_exit_code_output_and_input(world: World, tmp_path: Path) -> None:
    async def script(h: Command) -> int:
        await h.input_ended.wait()
        h.stdout.queue.put_nowait("é".encode()[:1])  # a character that arrives in two parts
        h.stdout.queue.put_nowait("é".encode()[1:])
        h.print("err", "stderr")
        return 3

    m = make(world)
    c = await session(m)
    world.script = script
    res = await m.exec(c, ["x"], stdin=b"in")
    assert (res.exit_code, res.stdout, res.stderr) == (3, "é", "err") and world.ran[-1].sent == [b"in"]

    async def count(h: Command) -> int:
        await h.input_ended.wait()
        h.print(str(sum(map(len, h.sent))))
        return 0

    world.script = count
    big = tmp_path / "up.zip"
    big.write_bytes(b"z" * (hosted.PIECE + 5))
    await m.put_file_streamed(c, "/workspace/x", "up.zip", str(big))
    assert [len(p) for p in world.ran[-1].sent] == [hosted.PIECE, 5]
    assert world.ran[-1].argv[-1] == "/workspace/x/up.zip"


async def test_a_command_that_ends_before_reading_its_input_is_no_error(world: World) -> None:
    async def closed(_: Any = None) -> None:
        raise anyio.BrokenResourceError

    async def script(h: Command) -> int:
        h.stdin.send = h.stdin.aclose = closed
        await asyncio.sleep(0.01)
        return 1

    m = make(world)
    c = await session(m)
    world.script = script
    assert (await m.exec(c, ["false"], stdin=b"in")).exit_code == 1


async def test_endless_output_does_not_fill_the_servers_memory(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def script(h: Command) -> int:
        if h.argv[:2] == [hosted.SLOT, "stop"]:
            next(c for c in world.in_slots() if c.argv[1:4] == h.argv[2:5]).killed.set()
        elif any("kill -TERM" in a for a in h.argv):
            next(c for c in world.in_slots() if "yes" in c.argv and not c.killed.is_set()).killed.set()
        elif "yes" in h.argv:
            while not h.killed.is_set():
                h.print("y" * 1000)
                await asyncio.sleep(0.001)
            return 137
        return 0

    monkeypatch.setattr(hosted, "MAX_EXEC_CHARS", 50_000)
    monkeypatch.setattr(hosted, "HEAD_CHARS", 100)
    monkeypatch.setattr(hosted, "TAIL_CHARS", 200)
    m = make(world)
    c = await session(m)
    world.script = script
    with pytest.raises(SandboxError) as err:
        await m.exec(c, ["yes"])
    assert err.value.code == "output_too_large"
    with pytest.raises(SandboxError) as err:
        await m.exec(c, ["yes"], timeout_s=0.02)
    assert err.value.code == "timeout"
    res = await m.exec_stream(c, "yes", timeout_s=0.05)
    assert res.timed_out and res.killed and res.exit_code == 137
    assert len(res.stdout) < 400 and "characters omitted" in res.stdout
    assert all(run.killed.is_set() for run in world.in_slots() if "yes" in run.argv)


# ---------------------------------------------------------------------- running time
async def test_a_sandbox_gets_more_time_only_while_it_works(
    world: World, clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosted, "KEEP_EVERY_S", 0.001)

    async def script(_: Command) -> int:
        for _i in range(9):  # a command of 15 minutes
            clock.t += 100
            await asyncio.sleep(0.02)
        return 0

    m = make(world)
    c = await session(m)
    await m.exec(c, ["quick"])
    assert not world.did("extend")  # the first five minutes are enough: no request for a short command
    world.script = script
    res = await m.exec(c, ["slow"], timeout_s=900)
    assert res.exit_code == 0 and len(world.made) == 1
    more = [entry[2] for entry in world.did("extend")]
    assert 3 <= len(more) <= 9 and max(more) <= 300
    assert 600 <= sum(more) <= 900  # Vercel adds these up, so the end stays five minutes ahead


async def test_an_old_sandbox_is_replaced_between_two_commands_but_never_under_one(
    world: World, clock: Any
) -> None:
    m = make(world)
    c = await session(m)
    first = world.made[0][0]
    for _ in range(16):
        clock.t += 100
        await m.exec(c, ["a"])
    hold = asyncio.Event()

    async def script(h: Command) -> int:
        if "long" in h.argv:
            await hold.wait()
        return 0

    world.script = script
    long = asyncio.ensure_future(m.exec(c, ["long"], timeout_s=900))
    await until(lambda: "long" in world.ran[-1].argv)
    for _ in range(3):
        clock.t += 100
        await m.exec(c, ["b"])
    assert list(world.boxes) == [first]
    hold.set()
    assert (await long).exit_code == 0
    await m.exec(c, ["c"])
    assert len(world.made) == 2 and world.did("stop") == [("stop", first)]


async def test_a_sandbox_that_stopped_early_is_replaced_and_the_command_sent_once_more(world: World) -> None:
    m = make(world)
    c = await session(m)
    world.boxes.clear()
    before = len(world.ran)
    assert (await m.exec(c, ["a"])).exit_code == 0
    assert len(world.made) == 2 and len(world.ran) == before + 1


async def test_a_sandbox_that_cannot_be_extended_is_replaced(world: World, clock: Any) -> None:
    m = make(world)
    c = await session(m)
    clock.t += 200
    world.extend_error = VercelError(*STOPPED)
    world.boxes.clear()
    assert (await m.exec(c, ["a"])).exit_code == 0 and len(world.made) == 2


async def test_a_command_that_may_have_started_is_not_sent_twice(world: World) -> None:
    m = make(world)
    c = await session(m)
    before = len(world.ran)
    world.start_errors = [TimeoutError("no answer")]
    with pytest.raises(SandboxError) as err:
        await m.exec(c, ["a"])
    assert err.value.code == "sandbox_unavailable" and len(world.ran) == before
    world.start_errors = [TimeoutError("no answer")]
    res = await m.exec_stream(c, "a")
    assert res.exit_code == -1 and hosted.UNAVAILABLE in res.stderr


async def test_only_so_many_sandboxes_run_at_once(world: World, clock: Any) -> None:
    m = make(world, SANDBOX_MAX_RUNNING=2)
    a = await session(m, "PA1")
    clock.t += 1
    b = await session(m, "PB1")
    clock.t += 1
    await m.exec(a, ["x"])  # now OB is the one unused longest
    c = await session(m, "PC1")
    assert [entry[1][:6] for entry in world.did("stop")] == ["ca-ob-"]
    hold = asyncio.Event()

    async def script(_: Command) -> int:
        await hold.wait()
        return 0

    world.script = script
    clock.t += 1
    before = len(world.ran)
    jobs = [asyncio.ensure_future(m.exec(x, ["long"])) for x in (a, c)]
    await until(lambda: len(world.ran) == before + 2)
    with pytest.raises(SandboxError) as err:  # every sandbox runs a command: the next visitor has to wait
        await m.exec(b, ["x"])
    assert err.value.code == "all_busy"
    hold.set()
    await asyncio.gather(*jobs)


async def test_errors_of_the_service(world: World) -> None:
    m = make(world)
    for error, code in (
        (VercelError(429, "rate_limited"), "all_busy"),
        (VercelError(402, "payment_required"), "all_busy"),
        (VercelError(404, "not_found"), "sandbox_unavailable"),  # the template: no fault of the project
        (ConnectionError("x"), "sandbox_unavailable"),
    ):
        world.fork_errors = [error]
        with pytest.raises(SandboxError) as err:
            await m.ensure_volume("PA1")
        assert err.value.code == code


# ---------------------------------------------------------------------- deleting
async def test_deleting_a_project_deletes_its_files_and_the_last_one_the_drive(world: World) -> None:
    m = make(world)
    await session(m)
    assert await m.remove_volume(volume_name("PA1")) is True
    assert world.ran[-1].argv == [hosted.SLOT, "remove", volume_name("PA1")] and world.drives
    m.book.left = 0  # type: ignore[attr-defined]
    await session(m)
    assert await m.remove_volume(volume_name("PA1")) is True
    assert not world.drives and not world.boxes
    assert await m.remove_volume(volume_name("PA1")) is False


async def test_a_deleted_session_leaves_nothing(world: World) -> None:
    m = make(world)
    await session(m)
    await Workspace(m, "PA1").drop_session("S1")
    assert [hosted.SLOT, "leave", volume_name("PA1"), "s1"] in [c.argv for c in world.ran]


# ---------------------------------------------------------------------- computing time
async def test_figures_come_from_inside_while_it_runs_and_from_vercel_afterwards(
    world: World, clock: Any
) -> None:
    m = make(world)
    book: Any = m.book
    c = await session(m)
    name = world.made[0][0]
    world.ticks = 1500
    clock.t += 60
    await m.stop_idle()
    live = book.saved[-1]
    assert (live.id, live.owner, live.cpu_ms, live.duration_ms) == (f"sbx_{name}", "OA", 16_000, 60_000)
    await m.stop_idle()
    assert len(world.did("cpu")) == 1  # nothing ran since: an idle sandbox is left alone
    await m.exec(c, ["x"])
    await m.stop_idle()
    assert len(world.did("cpu")) == 2

    async def figures() -> list[dict[str, Any]]:
        assert name in world.listed  # Vercel forgets the figures of a sandbox that is deleted
        run = {"createdAt": 1797876000000, "memory": 2048, "activeCpuDurationMs": 17_000, "duration": 361_000}
        return [
            {"id": "a", "sourceSandboxName": name, "networkTransfer": {"egress": 5}, **run},
            {"id": "b", "sourceSandboxName": "coding-agent-template", **run},
        ]

    m._figures = figures  # type: ignore[method-assign]
    clock.t += 301  # Vercel has stopped it by now
    await m.stop_idle()
    first, second = book.saved[-2:]
    assert (first.owner, first.cpu_ms, first.egress_bytes) == ("OA", 17_000, 5) and second.owner is None
    assert not world.boxes and not world.listed and not m._boxes


@pytest.mark.parametrize("ends_first", [True, False])
async def test_at_a_limit_the_running_command_ends_with_the_reason(world: World, ends_first: bool) -> None:
    async def script(h: Command) -> int:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            if ends_first:
                return 143  # Vercel may end the command before the sandbox
            raise
        return 0

    m = make(world)
    book: Any = m.book
    c = await session(m)
    world.script = script
    job = asyncio.ensure_future(m.exec(c, ["long"]))
    await until(lambda: "long" in world.ran[-1].argv)
    book.refuse["OA"] = SandboxError("compute_limit", "used up")
    assert len(await m.stop_idle()) == 1 and not world.boxes
    with pytest.raises(SandboxError) as err:
        await job
    assert err.value.code == "compute_limit"
    with pytest.raises(SandboxError) as err:
        await m.exec(c, ["next"])
    assert err.value.code == "compute_limit" and len(world.made) == 1


# ---------------------------------------------------------------------- settings and files that must agree
def test_the_backend_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager, "_manager", None)
    monkeypatch.setenv("SANDBOX_BACKEND", "vercel")
    get_settings.cache_clear()
    try:
        assert isinstance(manager.get_manager(), HostedManager)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_neons_address_works_as_it_is_copied() -> None:
    copied = "postgresql://u:p@ep-x-pooler.us-west-2.aws.neon.tech/db?sslmode=require&channel_binding=require"
    assert (
        async_database_url(copied) == "postgresql+asyncpg://u:p@ep-x.us-west-2.aws.neon.tech/db?ssl=require"
    )


def test_a_leading_dot_covers_the_domain_and_its_subdomains(tmp_path: Path) -> None:
    file = tmp_path / "d.txt"
    file.write_text("# note\n.github.com\nnodejs.org  # node-gyp\n\n")
    assert allowed_domains(file) == ["github.com", "*.github.com", "nodejs.org"]


ROOT = BACKEND_DIR.parent
needs_repo = pytest.mark.skipif(not (ROOT / "sandbox").is_dir(), reason="only the backend folder is here")


@needs_repo
def test_both_sandboxes_have_the_same_tools_and_settings() -> None:
    local, remote = (
        (ROOT / "sandbox" / n).read_text(encoding="utf-8") for n in ("Dockerfile", "hosted-setup.sh")
    )

    def packages(text: str) -> set[str]:
        block = re.search(r"--no-install-recommends(.*?)(?:&&|>/dev/null)", text, re.S)
        assert block
        return set(block.group(1).replace("\\", " ").split())

    assert packages(local) <= packages(remote)
    env = dict(re.findall(r"^\s*(?:ENV )?([A-Z_]+)=(\S+)", local, re.M))
    for name, value in env.items():
        if name not in {"DEBIAN_FRONTEND", "PIP_NO_CACHE_DIR", "PATH"}:
            assert BASE_ENV[name] == value, name


@needs_repo
def test_both_ways_out_allow_the_same_domains() -> None:
    lists = (ROOT / "deploy/egress/allowed-domains.txt", BACKEND_DIR / "config/sandbox-domains.txt")
    first, second = (allowed_domains(p) for p in lists)
    assert first == second
