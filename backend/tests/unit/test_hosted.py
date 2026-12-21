"""HostedManager against a scripted E2B (ADR 0048): when a sandbox is made, kept, paused and resumed, and what its
commands get. The same manager runs real commands in tests/support/docker_e2b.py."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from e2b import CommandExitException, RateLimitException, SandboxNotFoundException
from e2b.exceptions import SandboxNotRunningException

from app.core.settings import BACKEND_DIR, Settings, async_database_url, get_settings
from app.sandbox import hosted, manager
from app.sandbox.hosted import BASE_ENV, HostedManager, allowed_domains
from app.sandbox.manager import SandboxError, volume_name
from app.sandbox.workspace import Workspace

Script = Callable[["Handle"], Any]


class Handle:
    def __init__(self, box: Box, argv: list[str], o: dict[str, Any]) -> None:
        self.box, self.argv, self.o = box, argv, o
        self.killed = asyncio.Event()
        self.task = asyncio.ensure_future(box.world.script(self))

    async def wait(self) -> Any:
        code = await self.task
        if code:
            raise CommandExitException(stdout=None, stderr=None, exit_code=code, error=None)
        return SimpleNamespace(exit_code=0)

    async def kill(self) -> bool:
        self.killed.set()
        return True

    async def disconnect(self) -> None:
        self.task.cancel()


class Box:
    def __init__(self, world: World, sandbox_id: str) -> None:
        self.world, self.sandbox_id = world, sandbox_id
        self.commands = SimpleNamespace(run=self._run)
        self.files = SimpleNamespace(write=self._write)

    async def _run(self, cmd: str, **o: Any) -> Handle:
        if self.world.start_errors:
            raise self.world.start_errors.pop(0)
        handle = Handle(self, [*o["shell"], cmd], o)
        self.world.ran.append(handle)
        return handle

    async def _write(self, path: str, data: Any, user: str, request_timeout: float) -> None:
        self.world.log.append(("write", path, user))

    async def pause(self) -> None:
        self.world.log.append(("pause", self.sandbox_id))

    async def set_timeout(self, seconds: int) -> None:
        self.world.log.append(("set_timeout", seconds))

    async def update_network(self, network: dict[str, Any]) -> None:
        self.world.log.append(("network", network))


async def ok(_: Handle) -> int:
    return 0


class World:
    """Stands for e2b.AsyncSandbox (the class): what exists at E2B, and every request it got."""

    def __init__(self) -> None:
        self.made: dict[str, dict[str, Any]] = {}
        self.log: list[tuple[Any, ...]] = []
        self.ran: list[Handle] = []
        self.start_errors: list[Exception] = []
        self.create_error: Exception | None = None
        self.script: Script = ok

    async def create(self, template: str, **o: Any) -> Box:
        if self.create_error:
            raise self.create_error
        sid = f"sb{len(self.made)}"
        self.made[sid] = {"template": template, "started_at": datetime.now(UTC), **o}
        self.log.append(("create", sid))
        return Box(self, sid)

    async def connect(self, sandbox_id: str, *, timeout: int, api_key: str) -> Box:
        if sandbox_id not in self.made:
            raise SandboxNotFoundException("gone")
        self.log.append(("connect", sandbox_id, timeout))
        return Box(self, sandbox_id)

    async def kill(self, sandbox_id: str, *, api_key: str) -> bool:
        return self.made.pop(sandbox_id, None) is not None

    def list(self, *, query: Any, limit: int | None, api_key: str) -> Any:
        found = [
            SimpleNamespace(sandbox_id=sid, started_at=m["started_at"])
            for sid, m in self.made.items()
            if query.metadata.items() <= m["metadata"].items()
        ]
        pager = SimpleNamespace(has_next=True)

        async def next_items() -> Any:
            pager.has_next = False
            return found

        pager.next_items = next_items
        return pager

    def did(self, what: str) -> list[tuple[Any, ...]]:
        return [entry for entry in self.log if entry[0] == what]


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
    return HostedManager(
        Settings(SANDBOX_BACKEND="e2b", E2B_API_KEY="k", E2B_IDLE_S=300, **settings), sdk=world
    )


async def session(m: HostedManager, project: str = "P1", sid: str = "S1", **o: Any) -> Any:
    await m.ensure_volume(project)
    return await m.ensure_session_container(project, sid, **o)


# ---------------------------------------------------------------------- one closed sandbox per project
async def test_a_project_gets_one_sandbox_that_is_closed_to_the_internet(world: World) -> None:
    m = make(world)
    await session(m)
    await session(m, sid="S2")
    await session(m, "P2")
    first, second = world.made.values()
    assert first["metadata"] == {"app": "ca", "volume": volume_name("P1")}
    assert second["metadata"]["volume"] == volume_name("P2")
    net = first["network"]
    assert net["deny_out"] == ["0.0.0.0/0"]
    assert {"github.com", "*.github.com", "nodejs.org"} <= set(net["allow_out"])
    assert net["allow_public_traffic"] is False and net["expose_localhost_ports"] is False
    assert first["lifecycle"]["on_timeout"] == "pause"  # killing it would delete the project's files


async def test_a_session_never_starts_an_empty_sandbox_for_a_lost_project(world: World) -> None:
    m = make(world)
    with pytest.raises(SandboxError) as err:
        await m.ensure_session_container("P1", "S1")
    assert err.value.code == "sandbox_gone" and not world.made


async def test_a_restarted_server_finds_the_sandbox_again(world: World) -> None:
    await session(make(world))
    m = make(world)
    await session(m)
    assert len(world.made) == 1 and len(world.did("connect")) == 1


async def test_no_network_is_a_rule_of_the_sandbox_and_a_push_lifts_it(world: World) -> None:
    m = make(world)
    await session(m, network="none")
    assert world.did("network")[-1][1] == {"deny_out": ["0.0.0.0/0"]}
    await Workspace(m, "P1")._import_container(network="none")  # nothing to change for an unzip
    assert len(world.did("network")) == 1
    await Workspace(m, "P1")._import_container(network="bridge")
    assert "github.com" in world.did("network")[-1][1]["allow_out"]


# ---------------------------------------------------------------------- commands
async def test_a_command_runs_in_its_sessions_slot_as_the_agent(world: World) -> None:
    m = make(world)
    c = await session(m, sid="S1")
    await m.exec(c, ["git", "status"], workdir="/workspace/repo", env={"X": "1"})
    run = world.ran[-1]
    assert run.argv[-6:] == [hosted.ENTER[-1], "s1", "agent", "/workspace/repo", "git", "status"]
    assert run.o["envs"]["HOME"] == "/home/agent" and run.o["envs"]["X"] == "1"


async def test_a_command_with_a_token_runs_as_another_user(world: World) -> None:
    m = make(world)
    c = await session(m)
    await m.exec(c, ["git", "push"], env={"CA_GIT_TOKEN": "t"}, secret=True)
    run = world.ran[-1]
    assert run.argv[-5:-3] == ["push", "courier"]
    # A `git` that the agent put into its own folder must not be the one that gets the token.
    assert "/home/agent" not in run.o["envs"]["PATH"] + run.o["envs"]["HOME"]


async def test_exit_code_and_output(world: World) -> None:
    async def script(h: Handle) -> int:
        h.o["on_stdout"]("out")
        h.o["on_stderr"]("err")
        return 3

    world.script = script
    m = make(world)
    res = await m.exec(await session(m), ["x"])
    assert (res.exit_code, res.stdout, res.stderr) == (3, "out", "err")


async def test_endless_output_does_not_fill_the_servers_memory(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def script(h: Handle) -> int:
        while not h.killed.is_set():
            sent = h.o["on_stdout"]("y" * 1000)
            if sent is not None:
                await sent
            await asyncio.sleep(0)
        return 137

    world.script = script
    monkeypatch.setattr(hosted, "MAX_EXEC_CHARS", 50_000)
    monkeypatch.setattr(hosted, "HEAD_CHARS", 100)
    monkeypatch.setattr(hosted, "TAIL_CHARS", 200)
    m = make(world)
    c = await session(m)
    with pytest.raises(SandboxError) as err:
        await m.exec(c, ["yes"])
    assert err.value.code == "output_too_large" and world.ran[-1].killed.is_set()
    res = await m.exec_stream(c, "yes", timeout_s=0.2)
    assert res.timed_out and len(res.stdout) < 400 and "characters omitted" in res.stdout


# ---------------------------------------------------------------------- running time (it is what E2B charges for)
async def test_a_sandbox_gets_more_time_only_while_it_works(
    world: World, clock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hosted, "KEEP_EVERY_S", 0.001)

    async def script(_: Handle) -> int:
        for _i in range(9):  # a command of 15 minutes
            clock.t += 100
            await asyncio.sleep(0.02)
        return 0

    m = make(world)
    c = await session(m)
    await m.exec(c, ["quick"], timeout_s=900)
    assert not world.did("connect")  # the first five minutes are enough: no request for a short command
    world.script = script
    res = await m.exec(c, ["slow"], timeout_s=900)
    assert res.exit_code == 0 and not world.did("pause")
    connects = world.did("connect")
    assert 3 <= len(connects) <= 9 and {entry[2] for entry in connects} == {300}


async def test_near_the_hour_an_idle_sandbox_takes_a_short_pause(world: World, clock: Any) -> None:
    m = make(world)
    c = await session(m)
    for _ in range(3600 // 100):  # used all the time, so it never pauses by itself
        clock.t += 100
        await m.exec(c, ["a"])
    assert len(world.did("pause")) == 1
    paused = world.log.index(world.did("pause")[0])
    assert world.log[paused + 1][0] == "connect"


async def test_a_sandbox_paused_early_is_resumed_and_the_command_sent_once_more(world: World) -> None:
    m = make(world)
    c = await session(m)
    world.start_errors = [SandboxNotRunningException("paused")]
    assert (await m.exec(c, ["a"])).exit_code == 0
    assert len(world.did("connect")) == 1 and len(world.ran) == 1


async def test_a_command_that_may_have_started_is_not_sent_twice(world: World) -> None:
    m = make(world)
    c = await session(m)
    world.start_errors = [TimeoutError("no answer")]
    with pytest.raises(SandboxError) as err:
        await m.exec(c, ["a"])
    assert err.value.code == "sandbox_unavailable" and not world.ran
    world.start_errors = [TimeoutError("no answer")]
    res = await m.exec_stream(c, "a")
    assert res.exit_code == -1 and hosted.UNAVAILABLE in res.stderr


async def test_only_so_many_sandboxes_run_at_once(world: World, clock: Any) -> None:
    m = make(world, SANDBOX_MAX_RUNNING=2)
    a = await session(m, "PA")
    clock.t += 1
    b = await session(m, "PB")
    clock.t += 1
    await m.exec(a, ["x"])  # now PB is the one unused longest
    await session(m, "PC")
    assert [entry[1] for entry in world.did("pause")] == ["sb1"]
    # Every sandbox is running a command: the next project has to wait.
    hold = asyncio.Event()

    async def script(_: Handle) -> int:
        await hold.wait()
        return 0

    world.script = script
    clock.t += 1
    jobs = [asyncio.ensure_future(m.exec(c, ["long"])) for c in (a, await session(m, "PC"))]
    while len(world.ran) < 3:
        await asyncio.sleep(0)
    with pytest.raises(SandboxError) as err:
        await m.exec(b, ["x"])
    assert err.value.code == "all_busy"
    hold.set()
    await asyncio.gather(*jobs)


async def test_e2bs_own_limit_reads_as_busy(world: World) -> None:
    world.create_error = RateLimitException("429")
    with pytest.raises(SandboxError) as err:
        await make(world).ensure_volume("P1")
    assert err.value.code == "all_busy"


async def test_deleting_a_project_deletes_its_sandbox(world: World) -> None:
    m = make(world)
    await session(m)
    assert await m.remove_volume(volume_name("P1")) is True
    assert not world.made
    assert await m.remove_volume(volume_name("P1")) is False


# ---------------------------------------------------------------------- settings and files that must agree
def test_the_backend_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager, "_manager", None)
    monkeypatch.setenv("SANDBOX_BACKEND", "e2b")
    get_settings.cache_clear()
    try:
        assert isinstance(manager.get_manager(), HostedManager)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="E2B_API_KEY"):
        Settings(SANDBOX_BACKEND="e2b").validate_worker()
    # Visitors' code runs at E2B, away from this server, so no isolated Docker network is asked for.
    Settings(SANDBOX_BACKEND="e2b", E2B_API_KEY="k", SIGNUP_ENABLED=True).validate_worker()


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
def test_both_sandbox_images_have_the_same_tools_and_settings() -> None:
    local, remote = (
        (ROOT / "sandbox" / n).read_text(encoding="utf-8") for n in ("Dockerfile", "e2b.Dockerfile")
    )

    def packages(text: str) -> set[str]:
        block = re.search(r"--no-install-recommends(.*?)&&", text, re.S)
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
