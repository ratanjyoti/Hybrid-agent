"""HostedManager: sandboxes on E2B instead of a local Docker engine (ADR 0048).

One E2B sandbox (a small virtual machine) holds one project: its files and every session of it. The rest of the app
keeps its idea of a "container" per session; here that is a slot inside the project's sandbox, with a /tmp and a home
folder of its own (sandbox/agent-tools/enter.sh). E2B pauses a sandbox that nobody uses, files and memory included, and
the next command resumes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import posixpath
import tarfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.ids import new_id
from app.core.logging import get_logger, redact_text
from app.core.settings import BACKEND_DIR, Settings
from app.sandbox.manager import (
    _GROUP_WRAPPER,
    ALL_BUSY,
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
    volume_name,
)
from app.sandbox.output import OutputBuffer

log = get_logger(__name__)

DOMAINS_FILE = BACKEND_DIR / "config" / "sandbox-domains.txt"
ALL_TRAFFIC = "0.0.0.0/0"
ENTER = ("/usr/bin/unshare", "--mount", "--propagation", "private", "--", "/opt/agent-tools/enter.sh")
LEAVE = "/opt/agent-tools/leave.sh"
UPLOADS = "/var/lib/ca/up"
MAIN_SLOT = "main"  # imports and clean-ups; sessions use their id
PUSH_SLOT = "push"

SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
# What sandbox/Dockerfile sets with ENV, and what the Docker backend adds to each container.
BASE_ENV = {
    "HOME": "/home/agent",
    "PATH": f"/home/agent/.local/bin:{SYSTEM_PATH}",
    "LANG": "C.UTF-8",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "PIP_ROOT_USER_ACTION": "ignore",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
    "NPM_CONFIG_UPDATE_NOTIFIER": "false",
    "NPM_CONFIG_FUND": "false",
    "NPM_CONFIG_AUDIT": "false",
    **GIT_ENV,
    **CACHE_ENV,
}
COURIER_ENV = {"HOME": "/nonexistent", "PATH": SYSTEM_PATH, "LANG": "C.UTF-8", **GIT_ENV}

# A sandbox runs for E2B_IDLE_S at a time. A command that starts, or still runs, in the second half of that gets it the
# same again. So it sleeps 2.5 to 5 minutes after its last command (with the default), and never stays up, and costs
# money, for the full time limit of a command that ended early.
KEEP_EVERY_S = 20.0
# E2B's free plan ends a run after one hour; a pause and resume starts a new hour. The longest command takes 15 minutes,
# so it still fits when a sandbox older than this takes its pause first.
RENEW_AFTER_S = 40 * 60.0
START_TIMEOUT_S = 60.0
UPLOAD_TIMEOUT_S = 300.0
# The worker shares a small server with the website: output beyond these must not fill its memory.
MAX_EXEC_CHARS = 16 * 1024 * 1024
HEAD_CHARS = 128 * 1024
TAIL_CHARS = 512 * 1024

UNAVAILABLE = "The service that runs the code did not answer. Try again in a minute."
GONE = "The files of this project are no longer on the service that runs the code. Import the project again."
NOT_FOUND = {"SandboxNotFoundException", "NotFoundException"}
NOT_RUNNING = {"SandboxNotRunningException", *NOT_FOUND}


def allowed_domains(path: Path = DOMAINS_FILE) -> list[str]:
    """`.example.com` in the file means the domain and everything below it; E2B wants those as two entries."""
    out: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        name = raw.split("#", 1)[0].strip()
        if name.startswith("."):
            out += [name[1:], f"*{name}"]
        elif name:
            out.append(name)
    return out


def network_rules(mode: str) -> dict[str, Any]:
    """Outgoing traffic: only the listed domains, or nothing at all."""
    rules: dict[str, Any] = {"deny_out": [ALL_TRAFFIC]}
    if mode != "none":
        rules["allow_out"] = allowed_domains()
    return rules


@dataclass(frozen=True)
class HostedContainer:
    """What the rest of the app holds as "the container": one slot in the project's sandbox."""

    name: str
    volume: str
    slot: str


@dataclass
class _Box:
    """One project's sandbox, as this process knows it. Times are time.monotonic()."""

    sandbox: Any
    network: str = "bridge"
    started: float = 0.0  # when its current run began
    until: float = 0.0  # when E2B pauses it
    last_used: float = 0.0
    running: int = 0  # commands in it now
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class HostedManager(SandboxManager):
    """The SandboxManager interface on E2B. `sdk` is e2b.AsyncSandbox, or a stand-in for tests."""

    def __init__(self, settings: Settings | None = None, sdk: Any = None) -> None:
        super().__init__(settings)
        self._sdk = sdk
        self._boxes: dict[str, _Box] = {}  # by volume name
        self._opening: dict[str, asyncio.Lock] = {}
        self._room = asyncio.Lock()

    # ------------------------------------------------------------------ E2B plumbing
    @property
    def sdk(self) -> Any:
        if self._sdk is None:
            from e2b import AsyncSandbox  # imported here: the Docker backend never needs it

            self._sdk = AsyncSandbox
        return self._sdk

    @property
    def _key(self) -> dict[str, str]:
        return {"api_key": self.settings.E2B_API_KEY}

    async def _call(self, what: str, call: Awaitable[Any]) -> Any:
        """One request to E2B. Its errors become a SandboxError with a message for the user; the log gets the type."""
        try:
            return await call
        except Exception as exc:
            kind = type(exc).__name__
            log.warning(
                "hosted.request_failed", what=what, error_type=kind, error=redact_text(str(exc))[:300]
            )
            if kind in NOT_FOUND:
                raise SandboxError("sandbox_gone", GONE) from exc
            if kind == "RateLimitException":
                raise SandboxError("all_busy", ALL_BUSY) from exc
            raise SandboxError("sandbox_unavailable", UNAVAILABLE) from exc

    def _labels(self, **extra: str) -> dict[str, str]:
        return {"app": self.settings.SANDBOX_PREFIX, **extra}

    async def _find(self, labels: dict[str, str], limit: int | None = None) -> list[Any]:
        """Our sandboxes with these labels, running or paused, oldest first."""
        from e2b import SandboxQuery

        async def pages() -> list[Any]:
            found: list[Any] = []
            pager = self.sdk.list(query=SandboxQuery(metadata=labels), limit=limit, **self._key)
            while pager.has_next:
                found += await pager.next_items()
                if limit is not None:
                    break
            return sorted(found, key=lambda info: info.started_at)

        found: list[Any] = await self._call("list", pages())
        return found

    async def ping(self) -> bool:
        try:
            await self._find(self._labels(), limit=1)
            return True
        except SandboxError:
            return False

    # ------------------------------------------------------------------ one sandbox per project
    async def _open(self, volume: str, *, create: bool) -> _Box | None:
        """The project's sandbox: known here, found at E2B, or made when `create` is set."""
        async with self._opening.setdefault(volume, asyncio.Lock()):
            box = self._boxes.get(volume)
            if box is not None:
                return box
            found = await self._find(self._labels(volume=volume))
            if found:
                # `until` is in the past and the network is unknown: the next command connects and sets both.
                age = time.time() - found[0].started_at.timestamp()
                box = _Box(sandbox=found[0], network="", started=time.monotonic() - max(age, 0.0))
            elif create:
                box = await self._create(volume)
            else:
                return None
            self._boxes[volume] = box
            return box

    async def _create(self, volume: str) -> _Box:
        idle = self.settings.E2B_IDLE_S
        async with self._room:
            await self._pause_for_room(volume)
            sandbox = await self._call(
                "create",
                self.sdk.create(
                    self.settings.E2B_TEMPLATE,
                    timeout=idle,
                    metadata=self._labels(volume=volume),
                    # No address of the sandbox is open to the internet, and it can reach only the listed domains.
                    network={
                        **network_rules("bridge"),
                        "allow_public_traffic": False,
                        "expose_localhost_ports": False,
                    },
                    lifecycle={"on_timeout": "pause", "auto_resume": False},
                    idempotency_key=new_id().lower(),
                    **self._key,
                ),
            )
        now = time.monotonic()
        log.info("hosted.created", volume=volume)
        return _Box(sandbox=sandbox, started=now, until=now + idle, last_used=now)

    async def _pause_for_room(self, volume: str) -> None:
        """At SANDBOX_MAX_RUNNING, pause the sandbox unused longest; refused when all of them run a command."""
        limit = self.settings.SANDBOX_MAX_RUNNING
        if not limit:
            return
        now = time.monotonic()
        others = [b for v, b in self._boxes.items() if v != volume and b.until > now]
        idle = sorted((b for b in others if not b.running), key=lambda b: b.last_used)
        for box in idle[: max(0, len(others) - limit + 1)]:
            await self._pause(box)
            others.remove(box)
        if len(others) >= limit:
            raise SandboxError("all_busy", ALL_BUSY)

    async def _pause(self, box: _Box) -> None:
        with contextlib.suppress(SandboxError):
            await self._call("pause", box.sandbox.pause())
        box.until = 0.0

    async def _ready(self, volume: str) -> _Box:
        """The project's sandbox, running for at least half of E2B_IDLE_S more."""
        known = volume in self._boxes
        try:
            return await self._running_box(volume)
        except SandboxError as exc:
            if exc.code != "sandbox_gone" or not known:
                raise
            return await self._running_box(volume)  # what we knew was out of date: ask E2B once more

    async def _running_box(self, volume: str) -> _Box:
        box = await self._open(volume, create=False)
        if box is None:
            raise SandboxError("sandbox_gone", GONE)
        async with box.lock:
            now = time.monotonic()
            if box.until > now and not box.running and now - box.started > RENEW_AFTER_S:
                await self._pause(box)
            if box.until - now >= self.settings.E2B_IDLE_S / 2:
                return box
            try:
                if box.until <= now:  # asleep
                    async with self._room:
                        await self._pause_for_room(volume)
                        await self._connect(box)
                    box.started = time.monotonic()
                else:
                    await self._connect(box)
            except SandboxError as exc:
                if exc.code == "sandbox_gone":
                    self._boxes.pop(volume, None)
                raise
            return box

    async def _connect(self, box: _Box) -> None:
        """Resume the sandbox, or keep a running one for E2B_IDLE_S from now."""
        seconds = self.settings.E2B_IDLE_S
        box.sandbox = await self._call(
            "connect", self.sdk.connect(box.sandbox.sandbox_id, timeout=seconds, **self._key)
        )
        box.until = time.monotonic() + seconds

    @contextlib.asynccontextmanager
    async def _in_use(self, volume: str, box: _Box) -> AsyncIterator[None]:
        """While a command runs or a file is sent: nothing pauses the sandbox to make room, and it gets more time."""

        async def keep() -> None:
            while True:
                await asyncio.sleep(KEEP_EVERY_S)
                with contextlib.suppress(SandboxError):
                    await self._ready(volume)

        box.running += 1
        keeper = asyncio.create_task(keep())
        try:
            yield
        finally:
            keeper.cancel()
            box.running -= 1
            box.last_used = time.monotonic()

    async def _set_network(self, volume: str, mode: str) -> None:
        box = await self._ready(volume)
        if box.network == mode:
            return
        await self._call("update_network", box.sandbox.update_network(network_rules(mode)))
        box.network = mode

    # ------------------------------------------------------------------ volumes and containers, as the app knows them
    async def ensure_volume(self, project_id: str) -> str:
        name = volume_name(project_id)
        await self._open(name, create=True)
        return name

    async def ensure_cache_volume(self, name: str) -> str:
        raise SandboxError("not_supported", "Evaluation runs need the Docker sandbox")

    async def remove_volume(self, name: str) -> bool:
        async with self._opening.setdefault(name, asyncio.Lock()):
            self._boxes.pop(name, None)
            found = await self._find(self._labels(volume=name))
            for info in found:
                await self._call("kill", self.sdk.kill(info.sandbox_id, **self._key))
        self._opening.pop(name, None)
        return bool(found)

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
        if marks.get(LABEL_KIND, "session") == "session":
            slot = marks.get(LABEL_SESSION, name).lower()
            await self._set_network(volume, network or self.settings.SANDBOX_NETWORK)
        else:
            slot = MAIN_SLOT
            if network == "bridge":  # a clone or a push, also in a project whose own code has no network
                await self._set_network(volume, "bridge")
        return HostedContainer(name=name, volume=volume, slot=slot)

    async def remove_container(self, name: str) -> None:
        """Nothing to do: commands of an import end with it, and end_session() ends a session's."""

    async def end_session(self, container: Any, session_id: str) -> None:
        """End the session's processes and remove its /tmp and home folder."""
        with contextlib.suppress(SandboxError):
            await self._root(container, [LEAVE, session_id.lower()])

    async def enforce_disk(self) -> list[str]:
        return []  # E2B gives every sandbox a disk of a fixed size

    async def stop_idle(self, idle_minutes: int | None = None) -> list[str]:
        return []  # E2B pauses a sandbox when its time is up

    async def janitor(self, keep_sessions: set[str] | None = None) -> list[str]:
        return []  # a deleted project removes its sandbox; a paused one costs nothing

    # ------------------------------------------------------------------ commands
    @contextlib.asynccontextmanager
    async def _command(
        self,
        volume: str,
        argv: list[str],
        *,
        env: dict[str, str],
        on_stdout: Callable[[str], Any],
        on_stderr: Callable[[str], Any],
    ) -> AsyncIterator[tuple[_Box, Any]]:
        """`argv`, started as root in the project's sandbox, which is in use until the block ends. When E2B says it is
        not running (paused earlier than this process thinks), it is resumed and the command, which never started, is
        sent once more."""
        for last_try in (False, True):
            box = await self._ready(volume)
            async with self._in_use(volume, box):
                try:
                    handle = await box.sandbox.commands.run(
                        argv[-1],
                        shell=argv[:-1],
                        background=True,
                        user="root",
                        cwd="/",
                        envs=env,
                        on_stdout=on_stdout,
                        on_stderr=on_stderr,
                        timeout=0,  # our callers have their own limits
                        request_timeout=START_TIMEOUT_S,
                        retain_output=False,
                    )
                except Exception as exc:
                    kind = type(exc).__name__
                    log.warning("hosted.start_failed", error_type=kind, retry=not last_try)
                    box.until = 0.0
                    if last_try or kind not in NOT_RUNNING:
                        raise SandboxError("sandbox_unavailable", UNAVAILABLE) from exc
                    continue
                yield box, handle
                return

    async def _finish(self, handle: Any) -> int:
        """Wait for the command's end; its exit code."""
        try:
            result = await handle.wait()
        except Exception as exc:
            code = getattr(exc, "exit_code", None)
            if code is None:
                raise
            return int(code)
        return int(result.exit_code)

    def _lost(self, box: _Box, exc: Exception) -> SandboxError:
        """The connection to a running command broke."""
        log.warning("hosted.command_lost", error_type=type(exc).__name__)
        box.until = 0.0  # connect again before the next command
        return SandboxError("sandbox_unavailable", UNAVAILABLE)

    async def _drop(self, handle: Any, ended: asyncio.Future[int]) -> None:
        """Kill a command that is still running and stop listening to it."""
        if ended.done():
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(handle.kill(), 10)
        with contextlib.suppress(Exception):
            await handle.disconnect()
        ended.cancel()

    async def _root(self, c: HostedContainer, argv: list[str], timeout_s: float = 30) -> int:
        """A helper of ours that needs root (leave.sh)."""
        async with self._command(
            c.volume,
            ["/usr/bin/env", *argv],
            env={"PATH": SYSTEM_PATH},
            on_stdout=lambda _: None,
            on_stderr=lambda _: None,
        ) as (box, handle):
            try:
                return await asyncio.wait_for(self._finish(handle), timeout_s)
            except Exception as exc:
                raise self._lost(box, exc) from exc

    async def exec(
        self,
        container: Any,
        cmd: list[str],
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 300,
        secret: bool = False,
    ) -> ExecResult:
        c: HostedContainer = container
        if stdin is not None:
            path = await self._upload(c, stdin)
            cmd = ["bash", "-c", 'exec <"$1"; rm -f -- "$1"; shift; exec "$@"', "ca-stdin", path, *cmd]
        # A command that is given a token runs as another user: the agent's processes in the same sandbox cannot read
        # its environment (with Docker it has a container of its own).
        slot, user, base = (PUSH_SLOT, "courier", COURIER_ENV) if secret else (c.slot, "agent", BASE_ENV)
        started = time.monotonic()
        out: dict[str, list[str]] = {"stdout": [], "stderr": []}
        size = 0
        full = asyncio.Event()

        def add(stream: str, text: str) -> None:
            nonlocal size
            size += len(text)
            if size > MAX_EXEC_CHARS:
                full.set()
            else:
                out[stream].append(text)

        async with self._command(
            c.volume,
            [*ENTER, slot, user, workdir or WORKSPACE, *cmd],
            env={**base, **(env or {})},
            on_stdout=lambda t: add("stdout", t),
            on_stderr=lambda t: add("stderr", t),
        ) as (box, handle):
            ended = asyncio.ensure_future(self._finish(handle))
            too_much = asyncio.ensure_future(full.wait())
            try:
                await asyncio.wait({ended, too_much}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
                if full.is_set():
                    raise SandboxError("output_too_large", "The command printed more than 16 MB")
                if not ended.done():
                    raise SandboxError("timeout", f"Command timed out after {timeout_s:.0f} s")
                try:
                    code = ended.result()
                except Exception as exc:
                    raise self._lost(box, exc) from exc
            finally:
                too_much.cancel()
                await self._drop(handle, ended)
        return ExecResult(
            exit_code=code,
            stdout="".join(out["stdout"]),
            stderr="".join(out["stderr"]),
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
        running = RunningExec(container=c, exec_key=key, pidfile=pidfile)
        self._running[key] = running
        queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue(maxsize=256)  # full: E2B's stream waits
        kept = {name: OutputBuffer(HEAD_CHARS, TAIL_CHARS) for name in ("stdout", "stderr")}
        started = time.monotonic()
        timed_out = False
        code = -1

        async def finish(handle: Any) -> int:
            try:
                return await self._finish(handle)
            finally:
                await queue.put(None)

        async def take(stream: str, text: str) -> None:
            kept[stream].append(text)
            if on_output is not None:
                await on_output(stream, text)

        argv = [*ENTER, c.slot, "agent", workdir or WORKSPACE]
        argv += ["bash", "-c", _GROUP_WRAPPER, "ca-exec", command, pidfile]
        try:
            async with self._command(
                c.volume,
                argv,
                env={**BASE_ENV, **(env or {})},
                on_stdout=lambda t: queue.put(("stdout", t)),
                on_stderr=lambda t: queue.put(("stderr", t)),
            ) as (box, handle):
                ended = asyncio.ensure_future(finish(handle))
                deadline = started + timeout_s
                try:
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            if timed_out:  # killed 5 s ago and the stream is still open: give up on it
                                break
                            timed_out = True
                            await self.kill(key)
                            deadline = time.monotonic() + 5.0
                            continue
                        try:
                            item = await asyncio.wait_for(queue.get(), timeout=remaining)
                        except TimeoutError:
                            continue
                        if item is None:
                            break
                        await take(*item)
                    # The queue's end mark is put just before `ended` is done; an unfinished one was given up on.
                    await asyncio.wait({ended}, timeout=1.0)
                    if ended.done():
                        try:
                            code = ended.result()
                        except Exception as exc:
                            raise self._lost(box, exc) from exc
                except asyncio.CancelledError:
                    await self.kill(key)
                    raise
                finally:
                    await self._drop(handle, ended)
        except SandboxError as exc:  # it did not start, or the connection to it broke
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
    async def _write(self, volume: str, path: str, data: Any) -> None:
        box = await self._ready(volume)
        async with self._in_use(volume, box):
            await self._call(
                "write",
                box.sandbox.files.write(path, data, user="agent", request_timeout=UPLOAD_TIMEOUT_S),
            )

    async def _upload(self, c: HostedContainer, data: bytes) -> str:
        path = f"{UPLOADS}/{new_id().lower()}"
        await self._write(c.volume, path, data)
        return path

    async def put_files(self, container: Any, dest_dir: str, files: dict[str, bytes]) -> None:
        c: HostedContainer = container
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for rel, data in files.items():
                info = tarfile.TarInfo(name=posixpath.normpath(rel))
                info.size = len(data)
                info.mode = 0o644
                info.mtime = int(time.time())
                tar.addfile(info, io.BytesIO(data))
        path = await self._upload(c, buf.getvalue())
        script = 'tar -xf "$1" -C "$2"; rc=$?; rm -f -- "$1"; exit "$rc"'
        done = await self.exec(c, ["bash", "-c", script, "ca-put", path, dest_dir], timeout_s=120)
        if done.exit_code != 0:
            raise SandboxError("copy_failed", done.stderr.strip()[-500:] or f"Could not copy to {dest_dir}")

    async def put_file_streamed(self, container: Any, dest_dir: str, name: str, src_path: str) -> None:
        c: HostedContainer = container
        with open(src_path, "rb") as fh:  # noqa: ASYNC230  (E2B's client reads it piece by piece while it sends)
            await self._write(c.volume, posixpath.join(dest_dir, name), fh)
