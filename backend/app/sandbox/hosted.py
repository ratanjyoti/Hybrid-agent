"""HostedManager: sandboxes at Vercel instead of a local Docker engine (ADR 0049).

A visitor has one drive at Vercel with the files of all their projects, and at most one sandbox (a small virtual machine)
that has the drive mounted. The sandbox is thrown away when nobody uses it: the drive stays, and the next command starts
a new one in a second or two. The rest of the app keeps its idea of a "container" per session; here that is a slot inside
the visitor's sandbox, with a /tmp, a home folder and processes of its own (sandbox/agent-tools/enter.sh).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import posixpath
import subprocess
import tarfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import httpx

from app.core.ids import new_id
from app.core.logging import get_logger, redact_text
from app.core.settings import BACKEND_DIR, Settings
from app.sandbox.hosted_usage import Book, Run
from app.sandbox.manager import (
    ALL_BUSY,
    CACHE,
    CACHE_ENV,
    GIT_ENV,
    LABEL_KIND,
    LABEL_SESSION,
    WORKSPACE,
    ExecResult,
    OnOutput,
    RunningExec,
    SandboxError,
    SandboxManager,
    _Utf8Stream,
    volume_name,
)
from app.sandbox.output import OutputBuffer

log = get_logger(__name__)

DOMAINS_FILE = BACKEND_DIR / "config" / "sandbox-domains.txt"
FIGURES_URL = "https://vercel.com/api/v2/sandboxes/sessions"
ENTER = "/opt/agent-tools/enter.sh"
SLOT = "/opt/agent-tools/slot.sh"
RUN = "/opt/agent-tools/run.py"
DRIVE = "/ca"  # where enter.sh and slot.sh expect it
DRIVE_BYTES = 1024**3  # the smallest drive there is; the free plan has room for 15 of them
MAIN_SLOT = "main"  # imports and clean-ups; sessions use their id
PUSH_SLOT = "push"

# What sandbox/Dockerfile sets with ENV, and what the Docker backend adds to each container. enter.sh sets HOME and PATH.
BASE_ENV = {
    "LANG": "C.UTF-8",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "PIP_ROOT_USER_ACTION": "ignore",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
    "NPM_CONFIG_UPDATE_NOTIFIER": "false",
    "NPM_CONFIG_FUND": "false",
    "NPM_CONFIG_AUDIT": "false",
    **GIT_ENV,
    # A drive is small and Vercel counts what is written to it: what can be downloaded again stays in the session's /tmp.
    **{k: v.replace(CACHE, "/tmp/.cache") for k, v in CACHE_ENV.items()},  # noqa: S108
    "UV_LINK_MODE": "copy",  # the cache is on another disk than the project
}
COURIER_ENV = {"LANG": "C.UTF-8", **GIT_ENV}

# A sandbox runs for VERCEL_IDLE_S at a time. A command that starts, or still runs, in the second half of that gets it
# the same again. So it ends 2.5 to 5 minutes after its last command (with the default).
KEEP_EVERY_S = 20.0
# The free plan ends every run after 45 minutes. The longest command takes 15, so it still fits when a sandbox older than
# this is replaced by a new one first.
RENEW_AFTER_S = 28 * 60.0
MAX_RUN_S = 45 * 60.0
REQUEST_TIMEOUT_S = 60.0
ATTACHED_WAIT_S = 20.0  # a drive is free again about three seconds after its sandbox was told to stop
# The worker shares a small server with the website: output beyond these must not fill its memory.
MAX_EXEC_CHARS = 16 * 1024 * 1024
HEAD_CHARS = 128 * 1024
TAIL_CHARS = 512 * 1024
PIECE = 512 * 1024  # of a file that is sent

UNAVAILABLE = "The service that runs the code did not answer. Try again in a minute."
GONE = (
    "The files of this project are no longer here. Files that nobody uses for some days can be deleted. "
    "Import the project again."
)
FULL = "There is no room for the files of another person right now. Try again in a few days."
NO_FILES = "ca: this project has no files"  # printed by enter.sh
NOT_RUNNING = "not_running"

Sink = Callable[[str, str], Awaitable[None]]  # (stream, text)


def allowed_domains(path: Path = DOMAINS_FILE) -> list[str]:
    """`.example.com` in the file means the domain and everything below it; Vercel wants those as two entries."""
    out: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        name = raw.split("#", 1)[0].strip()
        if name.startswith("."):
            out += [name[1:], f"*{name}"]
        elif name:
            out.append(name)
    return out


def _ended(exc: BaseException) -> bool:
    """Vercel says that the sandbox stopped, or is about to."""
    status, code = getattr(exc, "status_code", None), str(getattr(exc, "code", None) or "")
    return status == 410 or code.startswith("sandbox_s")  # sandbox_stopped, _stopping, _snapshotting


@dataclass(frozen=True)
class HostedContainer:
    """What the rest of the app holds as "the container": one slot in the visitor's sandbox."""

    name: str
    volume: str
    owner: str
    slot: str
    network: str = "bridge"


@dataclass
class _Box:
    """One visitor's sandbox, as this process knows it. Times are time.monotonic()."""

    owner: str
    sandbox: Any
    run: Any  # its one run: commands go to this, so none of them can start the sandbox a second time
    started: float
    until: float  # when Vercel stops it
    started_at: datetime
    last_used: float
    running: int = 0  # commands in it now
    used: bool = True  # since its computing time was last read
    ended_by: SandboxError | None = None  # we stopped it under its commands: what to tell them


class HostedManager(SandboxManager):
    """The SandboxManager interface at Vercel. `client` is a vercel.sandbox.SandboxClient, or a stand-in for tests."""

    def __init__(
        self, settings: Settings | None = None, client: Any = None, book: Book | None = None
    ) -> None:
        super().__init__(settings)
        self._vercel = client
        self.book = book or Book(self.settings)
        self._boxes: dict[str, _Box] = {}  # by owner
        self._locks: dict[str, asyncio.Lock] = {}
        self._room = asyncio.Lock()
        self._owners: dict[str, str] = {}  # by volume
        self._made: set[str] = set()  # volumes whose folders are on the drive
        self._ended: list[Any] = []  # stopped sandboxes that Vercel still lists
        self._figures_due = True

    # ------------------------------------------------------------------ requests to Vercel
    @property
    def vercel(self) -> Any:
        if self._vercel is None:
            # Imported here: the Docker backend never needs it.
            from vercel.sandbox import SandboxClient, SandboxCredentials, SandboxServiceOptions

            s = self.settings

            async def credentials() -> SandboxCredentials:
                return SandboxCredentials(s.VERCEL_TOKEN, s.VERCEL_TEAM_ID, s.VERCEL_PROJECT_ID)

            self._vercel = SandboxClient.create(
                options=SandboxServiceOptions(credentials_factory=credentials)
            )
        return self._vercel

    async def _call(self, what: str, call: Awaitable[Any], *, quiet: str = "") -> Any:
        """One request. Its errors become a SandboxError with a message for the user; the log gets the type."""
        try:
            return await asyncio.wait_for(call, REQUEST_TIMEOUT_S)
        except Exception as exc:
            status, code = getattr(exc, "status_code", None), str(getattr(exc, "code", None) or "")
            if not quiet or code != quiet:
                log.warning(
                    "hosted.request_failed",
                    what=what,
                    error_type=type(exc).__name__,
                    status=status,
                    code=code,
                    error=redact_text(str(exc))[:300],
                )
            if status == 404:
                raise SandboxError("sandbox_gone", GONE) from exc
            if _ended(exc):
                raise SandboxError(NOT_RUNNING, UNAVAILABLE) from exc
            if code == "drive_attached":
                raise SandboxError(code, UNAVAILABLE) from exc
            if status in (402, 429):  # a limit of Vercel's own
                raise SandboxError("all_busy", ALL_BUSY) from exc
            raise SandboxError("sandbox_unavailable", UNAVAILABLE) from exc

    def _name(self, owner: str) -> str:
        """The visitor's drive. Their sandboxes add a dash and a random part."""
        return f"{self.settings.SANDBOX_PREFIX}-{owner.lower()}"

    def _owner_in(self, sandbox_name: str) -> str | None:
        prefix = self.settings.SANDBOX_PREFIX + "-"
        if not sandbox_name.startswith(prefix):
            return None
        return sandbox_name.removeprefix(prefix).split("-", 1)[0].upper()

    async def ping(self) -> bool:
        try:
            await self._call("ping", self.vercel.get_sandbox(name=self.settings.VERCEL_TEMPLATE))
            return True
        except SandboxError:
            return False

    # ------------------------------------------------------------------ one drive and one sandbox per visitor
    def set_owner(self, project_id: str, owner_id: str) -> None:
        self._owners[volume_name(project_id)] = owner_id

    async def _owner(self, volume: str) -> str:
        owner = self._owners.get(volume) or await self.book.owner(volume)
        if owner is None:
            raise SandboxError("sandbox_gone", GONE)
        self._owners[volume] = owner
        return owner

    async def _ready(self, owner: str, *, create: bool = False) -> _Box:
        """The visitor's sandbox, running for at least half of VERCEL_IDLE_S more. `create` may make a new drive."""
        async with self._locks.setdefault(owner, asyncio.Lock()):
            box = self._boxes.get(owner)
            now = time.monotonic()
            if box is not None and box.until > now:
                if box.running or now - box.started <= RENEW_AFTER_S:
                    if await self._extend(box, now):
                        return box
                else:
                    await self._stop(box)
            if box is not None:
                self._forget(box)
            box = await self._start(owner, create=create)
            self._boxes[owner] = box
            return box

    async def _extend(self, box: _Box, now: float) -> bool:
        """More time for a sandbox in its second half; False when it has stopped."""
        last = box.started + MAX_RUN_S
        if box.until - now >= self.settings.VERCEL_IDLE_S / 2 or box.until >= last - 1:
            return True
        more = int(min(now + self.settings.VERCEL_IDLE_S, last) - box.until)
        try:
            await self._call("extend", box.sandbox.extend_execution_time_limit(more))
        except SandboxError as exc:
            if exc.code not in (NOT_RUNNING, "sandbox_gone"):
                raise
            box.until = 0.0
            return False
        box.until += more
        return True

    async def _start(self, owner: str, *, create: bool) -> _Box:
        await self.book.check(owner)
        await self._drive(owner, create=create)
        async with self._room:
            await self._stop_for_room(owner)
            deadline = time.monotonic() + ATTACHED_WAIT_S
            while True:
                now, started_at = time.monotonic(), datetime.now(UTC)
                try:
                    sandbox = await self._call("start", self._fork(owner), quiet="drive_attached")
                    break
                except SandboxError as exc:
                    # The drive is there, so it is the template that is missing.
                    if exc.code == "sandbox_gone":
                        log.error("hosted.template_missing", template=self.settings.VERCEL_TEMPLATE)
                    if exc.code != "drive_attached" or now > deadline:
                        code = "all_busy" if exc.code == "all_busy" else "sandbox_unavailable"
                        raise SandboxError(code, ALL_BUSY if code == "all_busy" else UNAVAILABLE) from exc
                await self._free_drive(owner)
        self._figures_due = True
        log.info("hosted.started", owner=owner, seconds=round(time.monotonic() - now, 1))
        return _Box(
            owner=owner,
            sandbox=sandbox,
            run=sandbox.current_session,
            started=now,
            until=now + self.settings.VERCEL_IDLE_S,
            started_at=started_at,
            last_used=now,
        )

    async def _fork(self, owner: str) -> Any:
        from vercel.sandbox import NetworkPolicy, SandboxResources

        s = self.settings
        return await self.vercel.fork_sandbox(
            source_sandbox=s.VERCEL_TEMPLATE,
            name=f"{self._name(owner)}-{new_id()[-8:].lower()}",
            persistent=False,  # only the drive outlives it
            mounts={DRIVE: self._name(owner)},
            execution_time_limit=s.VERCEL_IDLE_S,
            resources=SandboxResources(vcpus=s.VERCEL_VCPUS),
            # It can reach only the listed domains, and none of its ports is open to the internet.
            network_policy=NetworkPolicy.custom(allow={d: () for d in allowed_domains()}),
            region=s.VERCEL_REGION,
            tags={"app": s.SANDBOX_PREFIX},
        )

    async def _drive(self, owner: str, *, create: bool) -> None:
        name = self._name(owner)
        try:
            await self._call("get_drive", self.vercel.get_drive(name_or_id=name), quiet="not_found")
            return
        except SandboxError as exc:
            if exc.code != "sandbox_gone" or not create:
                raise
        async with self._room:
            await self._make_drive_room()
            made = self.vercel.get_or_create_drive(
                name=name, region=self.settings.VERCEL_REGION, max_size_bytes=DRIVE_BYTES
            )
            await self._call("make_drive", made)
        self._made = {v for v in self._made if self._owners.get(v) != owner}
        log.info("hosted.drive_made", owner=owner)

    async def _make_drive_room(self) -> None:
        """At VERCEL_MAX_DRIVES, delete the drive unused longest, if that is at least SANDBOX_KEEP_DAYS ago."""

        async def every() -> list[Any]:
            return [d async for d in self.vercel.query_drives(page_size=50)]

        drives = await self._call("list_drives", every())
        if len(drives) < self.settings.VERCEL_MAX_DRIVES:
            return
        prefix = self.settings.SANDBOX_PREFIX + "-"
        keep = {self._name(admin) for admin in await self.book.admins()}
        oldest_ms = (time.time() - self.settings.SANDBOX_KEEP_DAYS * 86_400) * 1000
        unused = [
            d
            for d in drives
            if d.name.startswith(prefix)
            and d.name not in keep
            and not d.current_sandbox_name
            and d.updated_at < oldest_ms  # every start of a sandbox changes it
        ]
        if not unused:
            raise SandboxError("no_room", FULL)
        drive = min(unused, key=lambda d: d.updated_at)
        log.warning("hosted.unused_drive_deleted", drive=drive.name)
        await self._call("delete_drive", self.vercel.delete_drive(name=drive.name))

    async def _free_drive(self, owner: str) -> None:
        """Another sandbox still has the drive: one that is stopping, or one from before a restart of this server."""
        with contextlib.suppress(SandboxError):
            drive = await self._call("get_drive", self.vercel.get_drive(name_or_id=self._name(owner)))
            if drive.current_sandbox_name:
                await self._end(drive.current_sandbox_name)
        await asyncio.sleep(0.5)

    async def _end(self, name: str) -> None:
        """Stop a sandbox that this process did not start."""
        with contextlib.suppress(SandboxError):
            sandbox = await self._call("get", self.vercel.get_sandbox(name=name), quiet="not_found")
            self._ended.append(sandbox)
            self._figures_due = True
            await self._call("stop", sandbox.stop(), quiet="not_found")

    async def _stop_for_room(self, owner: str) -> None:
        """At SANDBOX_MAX_RUNNING, stop the sandbox unused longest; refused when all of them run a command."""
        limit = self.settings.SANDBOX_MAX_RUNNING
        if not limit:
            return
        now = time.monotonic()
        others = [b for o, b in self._boxes.items() if o != owner and b.until > now]
        idle = sorted((b for b in others if not b.running), key=lambda b: b.last_used)
        for box in idle[: max(0, len(others) - limit + 1)]:
            await self._stop(box)
            others.remove(box)
        if len(others) >= limit:
            raise SandboxError("all_busy", ALL_BUSY)

    async def _stop(self, box: _Box) -> None:
        """End a sandbox. The drive keeps the files. It is deleted later (_settle): its figures go with it."""
        box.until = 0.0
        self._forget(box)
        self._ended.append(box.sandbox)
        with contextlib.suppress(SandboxError):
            await self._call("stop", box.sandbox.stop(), quiet="not_found")

    async def _settle(self) -> None:
        """Write down Vercel's figures of the finished runs, then delete their sandboxes."""
        ended = list(self._ended)
        await self.book.save(await self._finished_runs())
        for sandbox in ended:
            with contextlib.suppress(SandboxError):
                await self._call("delete", sandbox.destroy(), quiet="not_found")
            self._ended.remove(sandbox)

    def _forget(self, box: _Box) -> None:
        self._figures_due = True
        if self._boxes.get(box.owner) is box:
            del self._boxes[box.owner]

    @contextlib.asynccontextmanager
    async def _in_use(self, box: _Box) -> AsyncIterator[None]:
        """While a command runs: nothing stops the sandbox to make room, and it gets more time."""

        async def keep() -> None:
            while True:
                await asyncio.sleep(KEEP_EVERY_S)
                now = time.monotonic()
                if box.until > now:
                    with contextlib.suppress(SandboxError):
                        await self._extend(box, now)

        box.running += 1
        box.used = True
        keeper = asyncio.create_task(keep())
        try:
            yield
        finally:
            keeper.cancel()
            box.running -= 1
            box.last_used = time.monotonic()

    # ------------------------------------------------------------------ volumes and containers, as the app knows them
    async def ensure_volume(self, project_id: str) -> str:
        volume = volume_name(project_id)
        owner = await self._owner(volume)
        if volume not in self._made:
            await self._ready(owner, create=True)
            if await self._root(owner, ["add", volume]) != 0:
                raise SandboxError("sandbox_unavailable", UNAVAILABLE)
            self._made.add(volume)
        return volume

    async def ensure_cache_volume(self, name: str) -> str:
        raise SandboxError("not_supported", "Evaluation runs need the Docker sandbox")

    async def remove_volume(self, name: str) -> bool:
        """Delete a project's files. With the visitor's last project the drive goes too, which makes room for others."""
        self._made.discard(name)
        try:
            owner = await self._owner(name)
            await self._call(
                "get_drive", self.vercel.get_drive(name_or_id=self._name(owner)), quiet="not_found"
            )
        except SandboxError as exc:
            if exc.code != "sandbox_gone":
                raise
            return False
        if not await self.book.projects(owner):
            await self._remove_drive(owner)
        elif await self._root(owner, ["remove", name], timeout_s=120) != 0:
            raise SandboxError("sandbox_unavailable", UNAVAILABLE)
        self._owners.pop(name, None)
        return True

    async def _remove_drive(self, owner: str) -> None:
        async with self._locks.setdefault(owner, asyncio.Lock()):
            if box := self._boxes.get(owner):
                await self._stop(box)
            deadline = time.monotonic() + ATTACHED_WAIT_S
            while True:
                try:
                    delete = self.vercel.delete_drive(name=self._name(owner))
                    await self._call("delete_drive", delete, quiet="drive_attached")
                    return
                except SandboxError as exc:
                    if exc.code == "sandbox_gone":
                        return
                    if exc.code != "drive_attached" or time.monotonic() > deadline:
                        raise
                await self._free_drive(owner)

    async def ensure_container(
        self,
        name: str,
        *,
        volume: str,
        workdir: str = WORKSPACE,
        labels: dict[str, str] | None = None,
        network: str | None = None,
        cache_volume: str | None = None,
    ) -> Any:
        marks = labels or {}
        session = marks.get(LABEL_KIND, "session") == "session"
        return HostedContainer(
            name=name,
            volume=volume,
            owner=await self._owner(volume),
            slot=marks.get(LABEL_SESSION, name).lower() if session else MAIN_SLOT,
            network=network or self.settings.SANDBOX_NETWORK,
        )

    async def remove_container(self, name: str) -> None:
        """Nothing to do: commands of an import end with it, and end_session() ends a session's."""

    async def end_session(self, container: Any, session_id: str) -> None:
        """End the session's processes and remove its /tmp and home folder."""
        with contextlib.suppress(SandboxError):
            await self._root(container.owner, ["leave", container.volume, session_id.lower()])

    async def enforce_disk(self) -> list[str]:
        return []  # a drive has a fixed size, and everything else in a sandbox goes when it stops

    async def janitor(self, keep_sessions: set[str] | None = None) -> list[str]:
        """At the start of the worker: end sandboxes from before it, whose commands nobody waits for any more."""
        from vercel.sandbox import SandboxQueryByName

        prefix = self.settings.SANDBOX_PREFIX + "-"

        async def every() -> list[str]:
            query = SandboxQueryByName(name_prefix=prefix)
            return [b.name async for b in self.vercel.query_sandboxes(query=query, page_size=50)]

        ours = {box.sandbox.name for box in self._boxes.values()} | {sandbox.name for sandbox in self._ended}
        found: list[str] = await self._call("list", every())
        left = [name for name in found if name.startswith(prefix) and name not in ours]
        for name in left:
            await self._end(name)
        await self._settle()
        return left

    # ------------------------------------------------------------------ computing time (it is what runs out first)
    async def stop_idle(self, idle_minutes: int | None = None) -> list[str]:
        """Once a minute: clear away sandboxes that Vercel stopped, write down what all of them used, and stop those
        whose visitor, or the site, is over a limit."""
        now = time.monotonic()
        for box in [b for b in self._boxes.values() if b.until <= now and not b.running]:
            await self._stop(box)
        if self._figures_due:
            await self._settle()
            self._figures_due = False
        stopped = []
        for box in list(self._boxes.values()):
            if not box.used:
                continue
            box.used = bool(box.running)
            self._figures_due = True
            with contextlib.suppress(SandboxError, ValueError):
                await self.book.save([await self._live_run(box)])
            try:
                await self.book.check(box.owner)
            except SandboxError as exc:
                log.warning("hosted.stopped_at_limit", owner=box.owner)
                box.ended_by = exc
                await self._stop(box)
                stopped.append(str(box.sandbox.name))
        return stopped

    async def _live_run(self, box: _Box) -> Run:
        """Vercel gives its figures only after the stop, so a running sandbox is asked itself."""
        read = await self._call("cpu", box.run.run_command(SLOT, ["cpu"], sudo=True, capture_output=True))
        ticks = [int(n) for n in read.stdout.split()[1:9]]  # user nice system idle iowait irq softirq steal
        if len(ticks) < 8:
            raise ValueError("no figures")
        return Run(
            id=str(box.run.id),
            owner=box.owner,
            started_at=box.started_at,
            cpu_ms=(sum(ticks) - ticks[3] - ticks[4]) * 10,
            duration_ms=int((time.monotonic() - box.started) * 1000),
            memory_mb=2048 * self.settings.VERCEL_VCPUS,
        )

    async def _finished_runs(self) -> list[Run]:
        """The last runs with Vercel's own figures. A running one still has none."""
        return [
            Run(
                id=str(r["id"]),
                owner=self._owner_in(str(r.get("sourceSandboxName") or "")),
                started_at=datetime.fromtimestamp(r["createdAt"] / 1000, UTC),
                cpu_ms=int(r.get("activeCpuDurationMs") or 0),
                duration_ms=int(r.get("duration") or 0),
                memory_mb=int(r.get("memory") or 2048),
                egress_bytes=int((r.get("networkTransfer") or {}).get("egress") or 0),
            )
            for r in await self._call("figures", self._figures())
        ]

    async def _figures(self) -> list[dict[str, Any]]:
        """The library leaves these figures out of its objects, so this asks the same address itself."""
        s = self.settings
        async with httpx.AsyncClient(timeout=30) as http:
            res = await http.get(
                FIGURES_URL,
                params={"teamId": s.VERCEL_TEAM_ID, "project": s.VERCEL_PROJECT_ID, "limit": 50},
                headers={"Authorization": f"Bearer {s.VERCEL_TOKEN}"},
            )
            res.raise_for_status()
            found: list[dict[str, Any]] = res.json()["sessions"]
        return found

    # ------------------------------------------------------------------ commands
    @contextlib.asynccontextmanager
    async def _command(
        self,
        owner: str,
        argv: list[str],
        *,
        env: dict[str, str],
        sink: Sink,
        stdin: bytes | Path | None = None,
        group: tuple[str, str, str] | None = None,
    ) -> AsyncIterator[asyncio.Future[int]]:
        """`argv`, started as root in the visitor's sandbox, which is in use until the block ends; gives the future exit
        code. When Vercel says that the sandbox is not running (it stopped earlier than this process thinks), a new one
        is started and the command, which never started, is sent once more. `group` names the processes to kill when the
        block ends before the command."""
        for last_try in (False, True):
            box = await self._ready(owner)
            async with self._in_use(box):
                try:
                    handle = await asyncio.wait_for(
                        box.run.create_command(
                            argv[0],
                            argv[1:],
                            cwd="/",
                            env=env,
                            sudo=True,
                            stdin=None if stdin is None else subprocess.PIPE,
                        ),
                        REQUEST_TIMEOUT_S,
                    )
                except Exception as exc:
                    gone = _ended(exc) or getattr(exc, "status_code", None) == 404
                    log.warning("hosted.start_failed", error_type=type(exc).__name__, stopped=gone)
                    if gone:
                        box.until = 0.0
                    if last_try or not gone or box.ended_by:
                        raise box.ended_by or SandboxError("sandbox_unavailable", UNAVAILABLE) from exc
                    continue
                ended = asyncio.ensure_future(self._follow(box, handle, sink, stdin))
                try:
                    yield ended
                finally:
                    done = ended.done() and not ended.cancelled() and ended.exception() is None
                    if not done and group is not None and box.until > time.monotonic():
                        with contextlib.suppress(Exception):
                            await self._root(owner, ["stop", *group])
                    ended.cancel()
                    await asyncio.wait({ended}, timeout=5.0)
                return

    async def _follow(self, box: _Box, handle: Any, sink: Sink, stdin: bytes | Path | None) -> int:
        """Hand on the output until the command ends; its exit code."""
        one_at_a_time = asyncio.Lock()

        async def read(stream: str, reader: Any) -> None:
            text = _Utf8Stream()
            while True:
                try:
                    data = await reader.receive()
                except anyio.EndOfStream:
                    break
                async with one_at_a_time:
                    await sink(stream, text.feed(data))
            if rest := text.flush():
                async with one_at_a_time:
                    await sink(stream, rest)

        output = asyncio.gather(read("stdout", handle.stdout), read("stderr", handle.stderr))
        code = asyncio.ensure_future(handle.wait())  # asked at once: one round trip less at the end
        feeder = asyncio.ensure_future(self._feed(handle.stdin, stdin)) if stdin is not None else None
        try:
            await asyncio.gather(output, code)
            if box.ended_by:  # a sandbox that is being stopped ends its commands first
                raise box.ended_by
            return int(code.result())
        except SandboxError:  # from the sink
            raise
        except Exception as exc:
            log.warning("hosted.command_lost", error_type=type(exc).__name__, stopped=_ended(exc))
            if _ended(exc):
                box.until = 0.0
            raise box.ended_by or SandboxError("sandbox_unavailable", UNAVAILABLE) from exc
        finally:
            for task in (output, code, feeder):
                if task is not None:
                    task.cancel()

    async def _feed(self, stdin: Any, data: bytes | Path) -> None:
        """Send the command's input. A command that ends without reading all of it is no error."""
        with contextlib.suppress(anyio.BrokenResourceError, anyio.ClosedResourceError):
            if isinstance(data, bytes):
                await stdin.send(data)
            else:
                with open(data, "rb") as fh:  # noqa: ASYNC230  (small pieces of a file on our own disk)
                    while piece := fh.read(PIECE):
                        await stdin.send(piece)
            await stdin.aclose()

    async def _root(self, owner: str, args: list[str], *, timeout_s: float = 30) -> int:
        """A helper of ours that needs root (slot.sh)."""

        async def nowhere(_: str, __: str) -> None:
            return None

        async with self._command(owner, [SLOT, *args], env={}, sink=nowhere) as ended:
            await asyncio.wait({ended}, timeout=timeout_s)
            if not ended.done():
                raise SandboxError("sandbox_unavailable", UNAVAILABLE)
            return ended.result()

    def _enter(self, c: HostedContainer, user: str, workdir: str | None, cmd: list[str]) -> dict[str, Any]:
        """The arguments of _command() for a command in the session's slot."""
        slot, network = (PUSH_SLOT, "bridge") if user == "courier" else (c.slot, c.network)
        group = (c.volume, slot, new_id().lower())
        return {"argv": [ENTER, *group, user, network, workdir or WORKSPACE, *cmd], "group": group}

    def _check_files(self, c: HostedContainer, code: int, stderr: str) -> None:
        if code == 125 and stderr.strip() == NO_FILES:
            self._made.discard(c.volume)
            raise SandboxError("sandbox_gone", GONE)

    async def exec(
        self,
        container: Any,
        cmd: list[str],
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | Path | None = None,
        timeout_s: float = 300,
        secret: bool = False,
    ) -> ExecResult:
        c: HostedContainer = container
        # A command that is given a token runs as another user: the agent's processes in the same sandbox cannot read
        # its environment (with Docker it has a container of its own).
        user, base = ("courier", COURIER_ENV) if secret else ("agent", BASE_ENV)
        started = time.monotonic()
        out: dict[str, list[str]] = {"stdout": [], "stderr": []}
        size = 0

        async def add(stream: str, text: str) -> None:
            nonlocal size
            size += len(text)
            if size > MAX_EXEC_CHARS:
                raise SandboxError("output_too_large", "The command printed more than 16 MB")
            out[stream].append(text)

        async with self._command(
            c.owner, env={**base, **(env or {})}, sink=add, stdin=stdin, **self._enter(c, user, workdir, cmd)
        ) as ended:
            await asyncio.wait({ended}, timeout=timeout_s)
            if not ended.done():
                raise SandboxError("timeout", f"Command timed out after {timeout_s:.0f} s")
            code = ended.result()
        stderr = "".join(out["stderr"])
        self._check_files(c, code, stderr)
        return ExecResult(
            exit_code=code,
            stdout="".join(out["stdout"]),
            stderr=stderr,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def exec_stream(
        self,
        container: Any,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        timeout_s: float = 120,
        on_output: OnOutput | None = None,
        exec_key: str | None = None,
    ) -> ExecResult:
        """As in SandboxManager: `bash -lc command` in its own process group, streamed; kill(exec_key) ends it."""
        c: HostedContainer = container
        key = exec_key or new_id()
        pidfile = f"/tmp/ca-exec-{key}.pid"  # noqa: S108  (the session's own /tmp in the sandbox)
        running = RunningExec(container=container, exec_key=key, pidfile=pidfile)
        self._running[key] = running
        kept = {name: OutputBuffer(HEAD_CHARS, TAIL_CHARS) for name in ("stdout", "stderr")}
        started = time.monotonic()
        timed_out = False
        code = -1

        async def take(stream: str, text: str) -> None:
            kept[stream].append(text)
            if on_output is not None and text:
                await on_output(stream, text)

        cmd = ["python3", RUN, pidfile, command]
        try:
            async with self._command(
                c.owner, env={**BASE_ENV, **(env or {})}, sink=take, **self._enter(c, "agent", workdir, cmd)
            ) as ended:
                try:
                    await asyncio.wait({ended}, timeout=timeout_s)
                    if not ended.done():
                        timed_out = True
                        await self.kill(key)
                        await asyncio.wait({ended}, timeout=5.0)
                except asyncio.CancelledError:
                    await self.kill(key)
                    raise
                if ended.done():
                    code = ended.result()
            self._check_files(c, code, kept["stderr"].text())
        except SandboxError as exc:  # it did not start, or the connection to it broke
            code = -1
            await take("stderr", f"\n[sandbox error: {exc.message}]\n")
        finally:
            self._running.pop(key, None)
            running.done.set()
        return ExecResult(
            exit_code=code,
            stdout=kept["stdout"].text(),
            stderr=kept["stderr"].text(),
            timed_out=timed_out,
            killed=running.killed,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    # ------------------------------------------------------------------ files
    async def put_files(self, container: Any, dest_dir: str, files: dict[str, bytes]) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for rel, data in files.items():
                info = tarfile.TarInfo(name=posixpath.normpath(rel))
                info.size = len(data)
                info.mode = 0o644
                info.mtime = int(time.time())
                tar.addfile(info, io.BytesIO(data))
        unpack = ["tar", "-xf", "-", "-C", dest_dir]
        done = await self.exec(container, unpack, stdin=buf.getvalue(), timeout_s=120)
        if done.exit_code != 0:
            raise SandboxError("copy_failed", done.stderr.strip()[-500:] or f"Could not copy to {dest_dir}")

    async def put_file_streamed(self, container: Any, dest_dir: str, name: str, src_path: str) -> None:
        source = Path(src_path)
        size = source.stat().st_size  # noqa: ASYNC240
        receive = ["bash", "-c", 'cat >"$1" && wc -c <"$1"', "ca-put", posixpath.join(dest_dir, name)]
        done = await self.exec(container, receive, stdin=source, timeout_s=600)
        if done.exit_code != 0 or done.stdout.strip() != str(size):
            raise SandboxError("copy_failed", done.stderr.strip()[-500:] or f"Could not copy {name}")
