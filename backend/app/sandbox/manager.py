"""SandboxManager: per-session containers on a project volume (plan section 6).

Only the worker uses this module (it has the Docker socket). The Docker SDK is synchronous, so every call runs in a
thread. Commands run as `bash -lc` inside a fresh process group so `kill()` stops the whole tree.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import io
import json
import posixpath
import shlex
import shutil
import socket
import tarfile
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import docker
import docker.errors
from docker.models.containers import Container
from docker.utils.socket import frames_iter

from app.core.ids import new_id, short_id
from app.core.logging import get_logger
from app.core.settings import Settings, get_settings

log = get_logger(__name__)

WORKSPACE = "/workspace"
REPO = "/workspace/repo"
WORKTREES = "/workspace/.worktrees"
FILEOPS = "/opt/agent-tools/fileops.py"
LABEL_PROJECT = "ca.project"
LABEL_SESSION = "ca.session"
LABEL_KIND = "ca.kind"
AGENT_USER = "1000:1000"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Coding Agent",
    "GIT_AUTHOR_EMAIL": "agent@local",
    "GIT_COMMITTER_NAME": "Coding Agent",
    "GIT_COMMITTER_EMAIL": "agent@local",
    "GIT_TERMINAL_PROMPT": "0",
}
# Package caches live on the project volume, so a new session container reuses what earlier sessions downloaded
# (a slow link made every session fetch the same wheels again). They go with the project when it is deleted.
CACHE = "/workspace/.cache"
CACHE_ENV = {
    "XDG_CACHE_HOME": CACHE,
    "PIP_CACHE_DIR": f"{CACHE}/pip",
    "PIP_NO_CACHE_DIR": "",  # the image sets it to 1; pip reads an empty value as unset ("0"/"false" keep it off)
    "UV_CACHE_DIR": f"{CACHE}/uv",
    "npm_config_cache": f"{CACHE}/npm",
    # Slow networks: wait longer before a download counts as failed (defaults are 15 s for pip, 30 s for uv).
    "PIP_DEFAULT_TIMEOUT": "60",
    "UV_HTTP_TIMEOUT": "120",
}

# Runs the command in its own process group (set -m) and records the group id so kill() can stop it.
_GROUP_WRAPPER = (
    'set -m; bash -lc "$1" & pid=$!; printf "%s" "$pid" > "$2"; wait "$pid"; rc=$?; rm -f "$2"; exit "$rc"'
)

OnOutput = Callable[[str, str], Awaitable[None]]  # (stream: "stdout"|"stderr", text)


NO_ROOM = "The machine that runs the code has almost no disk space left. Try again later."
ALL_BUSY = "Too many sessions are running right now. Try again in a few minutes."


class SandboxError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str = ""
    timed_out: bool = False
    killed: bool = False
    duration_ms: int = 0

    @property
    def output(self) -> str:
        return self.stdout + (("\n" + self.stderr) if self.stderr else "")


@dataclass
class RunningExec:
    container: Container
    exec_key: str
    pidfile: str
    killed: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


def volume_name(project_id: str) -> str:
    return f"ca_ws_{project_id.lower()}"


def label(key: str) -> str:
    """A `ca.*` label under this worker's SANDBOX_PREFIX, so two workers on one Docker engine leave each other's
    containers alone (ADR 0047)."""
    return get_settings().SANDBOX_PREFIX + key.removeprefix("ca")


def session_container_name(session_id: str) -> str:
    return f"{get_settings().SANDBOX_PREFIX}-sbx-{short_id(session_id)}"


def import_container_name(project_id: str, op_id: str) -> str:
    """One maintenance container per operation (import, push, session cleanup): two at once must not share one."""
    return f"{get_settings().SANDBOX_PREFIX}-imp-{project_id.lower()}-{op_id.lower()}"


def worktree_path(session_id: str) -> str:
    return f"{WORKTREES}/{session_id}"


def proxy_env(url: str) -> dict[str, str]:
    """For sandboxes whose only way out is the egress proxy (ADR 0047): git, curl, pip, uv, npm and Node read these."""
    local = "localhost,127.0.0.1,::1"
    env = {name: url for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
    return {**env, "NO_PROXY": local, "no_proxy": local, "NODE_USE_ENV_PROXY": "1"}


GB = 1024**3
DU_EVERY_S = 30.0


class SandboxManager:
    def __init__(self, settings: Settings | None = None, client: docker.DockerClient | None = None) -> None:
        self.settings = settings or get_settings()
        self._client = client
        self._running: dict[str, RunningExec] = {}
        self._last_used: dict[str, float] = {}
        self._lock = asyncio.Lock()
        # How each container this process made was created: one removed under a running turn is made again (ADR 0035).
        self._specs: dict[str, dict[str, Any]] = {}
        # Containers stopped for using too much disk, with the message (ADR 0047). They stay stopped.
        self._blocked: dict[str, str] = {}
        self._measured: dict[str, float] = {}

    # ------------------------------------------------------------------ docker plumbing
    @property
    def client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env(timeout=120)
        return self._client

    async def _run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(fn, *args, **kwargs)

    async def ping(self) -> bool:
        try:
            return bool(await self._run(self.client.ping))
        except Exception:
            return False

    # ------------------------------------------------------------------ volumes
    def set_owner(self, project_id: str, owner_id: str) -> None:
        """Whose project it is, where the database does not say so: before its row is written, and after it is deleted.
        Only HostedManager needs it."""

    async def ensure_volume(self, project_id: str) -> str:
        name = volume_name(project_id)

        def _ensure() -> None:
            try:
                self.client.volumes.get(name)
            except docker.errors.NotFound:
                self.client.volumes.create(name=name, labels={label(LABEL_PROJECT): project_id})

        await self._run(_ensure)
        return name

    async def ensure_cache_volume(self, name: str) -> str:
        """Create a shared package-cache volume if needed and give it to the sandbox user.

        A new named volume belongs to root, so a short root container (no network, only the ownership capabilities)
        hands it to the agent user once. Used by evaluation runs, whose projects are fixed fixtures.
        """

        def _ensure() -> None:
            try:
                self.client.volumes.get(name)
            except docker.errors.NotFound:
                self.client.volumes.create(name=name, labels={label(LABEL_KIND): "cache"})
            self.client.containers.run(
                self.settings.SANDBOX_IMAGE,
                ["sh", "-c", f'[ "$(stat -c %u:%g /c)" = {AGENT_USER} ] || chown -R {AGENT_USER} /c'],
                user="0:0",
                volumes={name: {"bind": "/c", "mode": "rw"}},
                network_mode="none",
                cap_drop=["ALL"],
                cap_add=["CHOWN", "DAC_OVERRIDE", "FOWNER", "DAC_READ_SEARCH"],
                security_opt=["no-new-privileges"],
                remove=True,
            )

        await self._run(_ensure)
        return name

    async def remove_volume(self, name: str) -> bool:
        def _remove() -> bool:
            for c in self.client.containers.list(all=True, filters={"volume": name}):
                with contextlib.suppress(docker.errors.NotFound):
                    c.remove(force=True)
            try:
                self.client.volumes.get(name).remove(force=True)
                return True
            except docker.errors.NotFound:
                return False

        return bool(await self._run(_remove))

    # ------------------------------------------------------------------ containers
    def _create_kwargs(
        self,
        *,
        name: str,
        volume: str,
        workdir: str,
        labels: dict[str, str],
        network: str | None,
        cache_volume: str | None = None,
    ) -> dict[str, Any]:
        s = self.settings
        volumes = {volume: {"bind": WORKSPACE, "mode": "rw"}}
        if cache_volume:  # a shared cache mounted over the project's own /workspace/.cache (evaluation runs)
            volumes[cache_volume] = {"bind": CACHE, "mode": "rw"}
        network_mode = network or s.SANDBOX_NETWORK
        proxy: dict[str, str] = {}
        if network_mode != "none" and s.SANDBOX_EGRESS_NETWORK:
            # The only place that picks a network, so imports and pushes go through the proxy too (ADR 0047).
            network_mode, proxy = s.SANDBOX_EGRESS_NETWORK, proxy_env(s.SANDBOX_EGRESS_PROXY)
        return {
            "image": s.SANDBOX_IMAGE,
            "name": name,
            "command": ["sleep", "infinity"],
            "detach": True,
            "labels": {label(k): v for k, v in {LABEL_KIND: "session", **labels}.items()},
            "volumes": volumes,
            "working_dir": workdir,
            "user": AGENT_USER,
            "environment": {"HOME": "/home/agent", **GIT_ENV, **CACHE_ENV, **proxy},
            "nano_cpus": int(float(s.SANDBOX_CPUS) * 1_000_000_000),
            "mem_limit": s.SANDBOX_MEMORY,
            "pids_limit": 512,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges"],
            "privileged": False,
            "network_mode": network_mode,
            "tmpfs": {"/tmp": "rw,exec,nosuid,nodev,size=1g"},  # noqa: S108  (inside the sandbox)
            "init": True,
        }

    async def ensure_container(
        self,
        name: str,
        *,
        volume: str,
        workdir: str = WORKSPACE,
        labels: dict[str, str] | None = None,
        network: str | None = None,
        cache_volume: str | None = None,
    ) -> Container:
        """Return a running container with this name, creating or starting it as needed."""
        kwargs = self._create_kwargs(
            name=name,
            volume=volume,
            workdir=workdir,
            labels=labels or {},
            network=network,
            cache_volume=cache_volume,
        )

        def _ensure() -> Container:
            try:
                c = self.client.containers.get(name)
            except docker.errors.NotFound:
                self._make_room(name, kwargs["labels"])
                try:
                    return self.client.containers.run(**kwargs)
                except docker.errors.APIError as exc:  # created by a racing caller
                    if getattr(exc, "status_code", None) != 409:
                        raise
                    c = self.client.containers.get(name)
            if c.status != "running":
                self._make_room(name, kwargs["labels"])
                c.start()
                c.reload()
            return c

        await self._run(self._check_room, name)
        async with self._lock:
            container = await self._run(_ensure)
        self._specs[name] = kwargs
        self._last_used[name] = time.monotonic()
        return container

    async def ensure_session_container(
        self,
        project_id: str,
        session_id: str,
        *,
        network: str | None = None,
        cache_volume: str | None = None,
    ) -> Container:
        # The workdir stays /workspace: Docker would create a missing workdir as root, and the worktree does not exist
        # until create_worktree() runs. Every exec passes the worktree as its own workdir.
        return await self.ensure_container(
            session_container_name(session_id),
            volume=volume_name(project_id),
            workdir=WORKSPACE,
            labels={LABEL_PROJECT: project_id, LABEL_SESSION: session_id, LABEL_KIND: "session"},
            network=network,
            cache_volume=cache_volume,
        )

    async def remove_container(self, name: str) -> None:
        def _remove() -> None:
            with contextlib.suppress(docker.errors.NotFound):
                self.client.containers.get(name).remove(force=True)

        await self._run(_remove)
        self._last_used.pop(name, None)
        self._specs.pop(name, None)  # removed on purpose: never made again by a stray command
        self._blocked.pop(name, None)
        self._measured.pop(name, None)

    async def end_session(self, container: Container, session_id: str) -> None:
        """End what a deleted session left in `container`. Nothing here: its own container is removed with it."""

    # ------------------------------------------------------------------ limits for visitors' sandboxes (ADR 0047)
    def _make_room(self, name: str, labels: Mapping[str, str]) -> None:
        """Before a session container starts: at SANDBOX_MAX_RUNNING, stop the one unused longest (it starts again when
        it is needed). Refused when all of them are running a command. Import containers do not count: they are short,
        and the job slots limit them."""
        limit = self.settings.SANDBOX_MAX_RUNNING
        kind = label(LABEL_KIND)
        if not limit or labels.get(kind) != "session":
            return
        others = [
            c for c in self.client.containers.list(filters={"label": f"{kind}=session"}) if c.name != name
        ]
        busy = {r.container.name for r in self._running.values()}
        idle = sorted(
            (c for c in others if c.name not in busy), key=lambda c: self._last_used.get(c.name, 0.0)
        )
        for c in idle[: max(0, len(others) - limit + 1)]:
            with contextlib.suppress(docker.errors.NotFound):
                c.stop(timeout=1)
            others.remove(c)
        if len(others) >= limit:
            raise SandboxError("all_busy", ALL_BUSY)

    def _host_full(self) -> bool:
        """The drive with Docker's data is nearly full. Docker's own figures do not show it: its virtual disk reports
        hundreds of free GB that the drive does not have, so this reads a folder of the drive itself."""
        need = self.settings.HOST_MIN_FREE_GB
        return need > 0 and shutil.disk_usage(self.settings.HOST_DISK_PATH).free < need * GB

    def _check_room(self, name: str) -> None:
        if name in self._blocked:
            raise SandboxError("project_too_large", self._blocked[name])
        if self._host_full():
            raise SandboxError("no_room", NO_ROOM)

    def _used_mb(self, container: Container) -> int | None:
        """What a session container has written: its project's volume and its own home folder. None when that cannot be
        measured. `du` by its full path: the sandbox user can put another one first on the PATH."""
        try:
            _, out = container.exec_run(["/usr/bin/du", "-smc", WORKSPACE, "/home/agent"], user=AGENT_USER)
        except docker.errors.APIError:
            return None
        lines = out.decode("utf-8", "replace").strip().splitlines()
        total = lines[-1].split()[0] if lines else ""
        return int(total) if total.isdigit() else None

    async def enforce_disk(self) -> list[str]:
        """Stop session containers over SANDBOX_MAX_PROJECT_MB, and every one while the host's drive is nearly full.
        Files are kept: deleting the project frees the space. The worker calls this every few seconds."""
        limit = self.settings.SANDBOX_MAX_PROJECT_MB
        names = [n for n in self._last_used if n not in self._blocked]

        def _sweep() -> list[str]:
            full, stopped = self._host_full(), []
            for name in names:
                now = time.monotonic()
                if not full and (not limit or now - self._measured.get(name, -DU_EVERY_S) < DU_EVERY_S):
                    continue
                self._measured[name] = now
                with contextlib.suppress(docker.errors.APIError):
                    c = self.client.containers.get(name)
                    if c.status != "running":
                        continue
                    used = None if full else self._used_mb(c)
                    if used is not None and used <= limit:
                        continue
                    if used is not None:
                        self._blocked[name] = (
                            f"This project uses {used} MB; the limit is {limit} MB. "
                            "Delete it on the Projects page and start a smaller one."
                        )
                    # Not measurable (for example no process slot left for `du`): stopping it clears that.
                    c.stop(timeout=1)
                    stopped.append(name)
            return stopped

        stopped: list[str] = await self._run(_sweep)
        return stopped

    async def stop_idle(self, idle_minutes: int | None = None) -> list[str]:
        """Stop session containers unused for SANDBOX_IDLE_MINUTES (they restart on demand)."""
        limit = 60 * (idle_minutes if idle_minutes is not None else self.settings.SANDBOX_IDLE_MINUTES)
        now = time.monotonic()
        busy = {r.container.name for r in self._running.values()}
        stale = [n for n, t in self._last_used.items() if now - t > limit and n not in busy]

        def _stop(names: Iterable[str]) -> list[str]:
            stopped = []
            for n in names:
                try:
                    c = self.client.containers.get(n)
                    if c.status == "running":
                        c.stop(timeout=5)
                        stopped.append(n)
                except docker.errors.NotFound:
                    pass
            return stopped

        stopped: list[str] = await self._run(_stop, stale)
        for n in stale:
            self._last_used.pop(n, None)
        return stopped

    async def janitor(self, keep_sessions: set[str] | None = None) -> list[str]:
        """Remove sandbox containers whose session no longer exists, and every leftover import container."""
        keep = keep_sessions or set()

        def _sweep() -> list[str]:
            removed = []
            for c in self.client.containers.list(all=True, filters={"label": label(LABEL_KIND)}):
                kind = c.labels.get(label(LABEL_KIND))
                sid = c.labels.get(label(LABEL_SESSION))
                if kind == "import" or (kind == "session" and sid not in keep):
                    with contextlib.suppress(docker.errors.NotFound):
                        c.remove(force=True)
                        removed.append(c.name)
            return removed

        removed: list[str] = await self._run(_sweep)
        for name in removed:
            self._specs.pop(name, None)
        if removed:
            log.info("sandbox.janitor_removed", count=len(removed))
        return removed

    # ------------------------------------------------------------------ exec
    def _exec_create(self, container: Container, cmd: list[str], **kwargs: Any) -> str:
        """Create an exec (in a worker thread). A container that stop_idle() stopped is started again first: a run
        that waits for an approval or an answer longer than SANDBOX_IDLE_MINUTES must still be able to go on. One that
        was removed is made again (ADR 0035). One stopped for its disk use stays stopped (ADR 0047)."""
        self._check_room(container.name)
        api = self.client.api
        try:
            created = api.exec_create(container.id, cmd, **kwargs)
        except docker.errors.APIError as exc:
            status = 404 if isinstance(exc, docker.errors.NotFound) else getattr(exc, "status_code", None)
            if status == 404 and self._recreate(container):
                created = api.exec_create(container.id, cmd, **kwargs)
            elif status == 409:  # the container is not running
                self._make_room(container.name, container.labels)
                log.info("sandbox.restarted", container=container.name)
                api.start(container.id)
                created = api.exec_create(container.id, cmd, **kwargs)
            else:
                raise
        return str(created["Id"])

    def _recreate(self, container: Container) -> bool:
        """The container was removed under a running turn (a cleanup outside this worker, a `docker rm`). Its files are
        on the project volume, so a new one with the same settings carries on where it stopped. The object is updated
        in place, as Container.reload() does, so every holder of it reaches the new container. False when this process
        did not make the container, or removed it on purpose."""
        spec = self._specs.get(container.name)
        if spec is None:
            return False
        try:
            fresh = self.client.containers.run(**spec)
        except docker.errors.APIError as exc:  # made again by a racing command
            if getattr(exc, "status_code", None) != 409:
                raise
            fresh = self.client.containers.get(container.name)
            if fresh.status != "running":
                fresh.start()
                fresh.reload()
        container.attrs = fresh.attrs
        log.warning("sandbox.recreated", container=container.name)
        return True

    def _put_archive(self, container: Container, dest_dir: str, data: Any) -> bool:
        """put_archive (in a worker thread), making a removed container again first, as _exec_create does."""
        try:
            return bool(container.put_archive(dest_dir, data))
        except docker.errors.NotFound:
            if not self._recreate(container):
                raise
            if hasattr(data, "seek"):
                data.seek(0)
            return bool(container.put_archive(dest_dir, data))

    async def exec(
        self,
        container: Container,
        cmd: list[str],
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 300,
        secret: bool = False,
    ) -> ExecResult:
        """Run a command to completion (no process group). For short internal commands and tools. `secret`: `env` holds
        a token that the project's own processes must not see. Here such a command always gets a container of its own
        (Workspace.push_branch); HostedManager runs it as another user (ADR 0048)."""
        started = time.monotonic()
        self._last_used[container.name] = started

        def _exec() -> ExecResult:
            api = self.client.api
            exec_id = self._exec_create(
                container,
                cmd,
                stdin=stdin is not None,
                stdout=True,
                stderr=True,
                workdir=workdir,
                environment=env,
                user=AGENT_USER,
            )
            out = bytearray()
            err = bytearray()
            if stdin is not None:
                sock = api.exec_start(exec_id, socket=True)
                raw = getattr(sock, "_sock", sock)
                try:
                    raw.settimeout(timeout_s)
                    raw.sendall(stdin)
                    with contextlib.suppress(OSError):
                        raw.shutdown(socket.SHUT_WR)
                    for stream, data in frames_iter(sock, tty=False):
                        (out if stream == 1 else err).extend(data)
                finally:
                    # Close the socket, then the HTTP response that owns it (else its finalizer warns).
                    response = getattr(sock, "_response", None)
                    with contextlib.suppress(Exception):
                        sock.close()
                    if response is not None:
                        with contextlib.suppress(Exception):
                            response.close()
            else:
                stdout, stderr = api.exec_start(exec_id, demux=True)
                out.extend(stdout or b"")
                err.extend(stderr or b"")
            code = api.exec_inspect(exec_id).get("ExitCode")
            return ExecResult(
                exit_code=int(code if code is not None else -1),
                stdout=out.decode("utf-8", "replace"),
                stderr=err.decode("utf-8", "replace"),
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        try:
            return await asyncio.wait_for(self._run(_exec), timeout=timeout_s + 5)
        except TimeoutError as exc:
            raise SandboxError("timeout", f"Command timed out after {timeout_s:.0f} s") from exc

    async def sh(
        self,
        container: Container,
        script: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        timeout_s: float = 300,
        check: bool = True,
    ) -> ExecResult:
        """Run a short `bash -c` script; raise SandboxError on a non-zero exit when check is set."""
        res = await self.exec(
            container, ["bash", "-c", script], workdir=workdir, env=env, timeout_s=timeout_s
        )
        if check and res.exit_code != 0:
            raise SandboxError(
                "command_failed", (res.stderr or res.stdout).strip()[-2000:] or "command failed"
            )
        return res

    async def exec_stream(
        self,
        container: Container,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        timeout_s: float = 120,
        on_output: OnOutput | None = None,
        exec_key: str | None = None,
    ) -> ExecResult:
        """Run `bash -lc command` in its own process group, streaming output. Kill with kill(exec_key)."""
        key = exec_key or new_id()
        pidfile = f"/tmp/ca-exec-{key}.pid"  # noqa: S108  (tmpfs inside the sandbox)
        running = RunningExec(container=container, exec_key=key, pidfile=pidfile)
        self._running[key] = running
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
        out_parts: list[str] = []
        err_parts: list[str] = []
        started = time.monotonic()
        self._last_used[container.name] = started
        exec_holder: dict[str, str] = {}

        def _pump() -> None:
            api = self.client.api
            try:
                exec_id = self._exec_create(
                    container,
                    ["bash", "-c", _GROUP_WRAPPER, "ca-exec", command, pidfile],
                    stdout=True,
                    stderr=True,
                    workdir=workdir,
                    environment=env,
                    user=AGENT_USER,
                )
                exec_holder["id"] = exec_id
                decoders = {
                    "stdout": _Utf8Stream(),
                    "stderr": _Utf8Stream(),
                }
                for stdout, stderr in api.exec_start(exec_id, stream=True, demux=True):
                    for name, chunk in (("stdout", stdout), ("stderr", stderr)):
                        if chunk:
                            text = decoders[name].feed(chunk)
                            if text:
                                loop.call_soon_threadsafe(queue.put_nowait, (name, text))
                for name, dec in decoders.items():
                    tail = dec.flush()
                    if tail:
                        loop.call_soon_threadsafe(queue.put_nowait, (name, tail))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("stderr", f"\n[sandbox error: {exc}]\n"))
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        thread = threading.Thread(target=_pump, name=f"exec-{key}", daemon=True)
        thread.start()
        timed_out = False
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
                stream, text = item
                (out_parts if stream == "stdout" else err_parts).append(text)
                if on_output is not None:
                    await on_output(stream, text)
        except asyncio.CancelledError:
            await self.kill(key)
            raise
        finally:
            self._running.pop(key, None)
            running.done.set()

        code: int = -1
        if "id" in exec_holder:
            with contextlib.suppress(Exception):
                info = await self._run(self.client.api.exec_inspect, exec_holder["id"])
                if info.get("ExitCode") is not None:
                    code = int(info["ExitCode"])
        self._last_used[container.name] = time.monotonic()
        return ExecResult(
            exit_code=code,
            stdout="".join(out_parts),
            stderr="".join(err_parts),
            timed_out=timed_out,
            killed=running.killed,
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def kill(self, exec_key: str, grace_s: float = 1.0) -> bool:
        """TERM the command's process group, then KILL after `grace_s`."""
        running = self._running.get(exec_key)
        if running is None:
            return False
        running.killed = True
        script = (
            f"p=$(cat {shlex.quote(running.pidfile)} 2>/dev/null) || exit 0; "
            f'kill -TERM -- -"$p" 2>/dev/null; '
            f'for i in $(seq 1 {max(int(grace_s * 10), 1)}); do kill -0 -- -"$p" 2>/dev/null || exit 0; sleep 0.1; done; '
            f'kill -KILL -- -"$p" 2>/dev/null; exit 0'
        )
        with contextlib.suppress(Exception):
            await self.exec(running.container, ["bash", "-c", script], timeout_s=grace_s + 10)
        return True

    def running_keys(self) -> list[str]:
        return list(self._running)

    # ------------------------------------------------------------------ files
    async def fileops(
        self, container: Container, request: dict[str, Any], *, timeout_s: float = 60
    ) -> dict[str, Any]:
        """Call /opt/agent-tools/fileops.py with JSON on stdin; returns its JSON reply."""
        payload = json.dumps(request).encode("utf-8")
        res = await self.exec(container, ["python3", FILEOPS], stdin=payload, timeout_s=timeout_s)
        try:
            reply: dict[str, Any] = json.loads(res.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise SandboxError("fileops_failed", (res.stderr or res.stdout)[-1000:] or "no output") from exc
        return reply

    async def put_files(self, container: Container, dest_dir: str, files: dict[str, bytes]) -> None:
        """Copy files into the container (tar via the Docker API), owned by the agent user.

        Missing folders are made first, as the agent user: Docker would create them as root, and the agent could then
        not add or remove files in them (a merge into a project made from a template failed)."""
        dirs = sorted({posixpath.dirname(posixpath.normpath(rel)) for rel in files} - {"", "."})
        if dirs:
            made = await self.exec(container, ["mkdir", "-p", "--", *dirs], workdir=dest_dir, timeout_s=60)
            if made.exit_code != 0:
                raise SandboxError(
                    "copy_failed", (made.stderr or made.stdout).strip()[-500:] or "mkdir failed"
                )
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for rel, data in files.items():
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mode = 0o644
                info.uid = info.gid = 1000
                info.mtime = int(time.time())
                tar.addfile(info, io.BytesIO(data))
        buf.seek(0)
        ok = await self._run(self._put_archive, container, dest_dir, buf.getvalue())
        if not ok:
            raise SandboxError("copy_failed", f"Could not copy files to {dest_dir}")

    async def put_file_streamed(self, container: Container, dest_dir: str, name: str, src_path: str) -> None:
        """Copy one large host file (e.g. an uploaded zip) into the container without loading it in memory."""

        def _put() -> bool:
            with tempfile.TemporaryFile() as tmp:
                with tarfile.open(fileobj=tmp, mode="w") as tar:
                    info = tar.gettarinfo(src_path, arcname=name)
                    info.uid = info.gid = 1000
                    info.uname = info.gname = ""
                    info.mode = 0o644
                    with open(src_path, "rb") as fh:
                        tar.addfile(info, fh)
                tmp.seek(0)
                return self._put_archive(container, dest_dir, tmp)

        if not await self._run(_put):
            raise SandboxError("copy_failed", f"Could not copy {name} to {dest_dir}")


class _Utf8Stream:
    """Incremental UTF-8 decoder that never splits a multi-byte character across chunks."""

    def __init__(self) -> None:
        self._dec = codecs.getincrementaldecoder("utf-8")("replace")

    def feed(self, data: bytes) -> str:
        return self._dec.decode(data)

    def flush(self) -> str:
        return self._dec.decode(b"", final=True)


_manager: SandboxManager | None = None


def get_manager() -> SandboxManager:
    global _manager
    if _manager is None:
        if get_settings().SANDBOX_BACKEND == "vercel":
            from app.sandbox.hosted import HostedManager

            _manager = HostedManager()
        else:
            _manager = SandboxManager()
    return _manager
