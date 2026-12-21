"""A stand-in for `vercel.sandbox.SandboxClient` on the local Docker engine, so HostedManager runs the real sandbox scripts
without a Vercel account (ADR 0049). It covers the calls HostedManager makes, with Vercel's names, arguments and errors: a
drive is a Docker volume, a sandbox a container.

Not covered, because only Vercel itself can show it: the domain rules and the size of a drive (recorded, not applied), and
its figures. Build the image first: docker build -t coding-agent-sandbox-hosted:latest -f sandbox/hosted.Dockerfile sandbox
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import anyio
import docker
import docker.errors

from app.core.settings import Settings
from app.sandbox.hosted import HostedManager
from app.sandbox.hosted_usage import Book
from app.sandbox.manager import SandboxManager, session_container_name

IMAGE = os.environ.get("TEST_HOSTED_IMAGE", "coding-agent-sandbox-hosted:latest")
LABEL = "ca-hosted-test"
HOSTED = os.environ.get("TEST_SANDBOX") == "vercel"
_client: docker.DockerClient | None = None


def client() -> docker.DockerClient:
    global _client
    if _client is None:
        _client = docker.from_env(timeout=120)
    return _client


class VercelError(Exception):
    """Like SandboxApiError: what HostedManager reads of it."""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(f"HTTP {status_code}: {code}")
        self.status_code, self.code = status_code, code


STOPPED = (410, "sandbox_stopped")


class Reader:
    """Like the library's ByteReader: receive() until EndOfStream."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def receive(self) -> bytes:
        if (data := await self.queue.get()) is None:
            raise anyio.EndOfStream
        return data


class _Stdin:
    def __init__(self, sock: Any) -> None:
        self.sock = sock

    async def send(self, data: bytes) -> None:
        try:
            await asyncio.to_thread(self.sock.sendall, data)
        except OSError as exc:
            raise anyio.BrokenResourceError from exc

    async def aclose(self) -> None:
        import socket

        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError as exc:
            raise anyio.BrokenResourceError from exc


class _Command:
    """One command: `docker exec` as root, its output read by a thread."""

    def __init__(self, box: DockerSandbox, exec_id: str, sock: Any, raw: Any, stdin: bool) -> None:
        self.box, self.exec_id = box, exec_id
        self.stdout, self.stderr = Reader(), Reader()
        self.stdin = _Stdin(raw) if stdin else None
        loop = asyncio.get_running_loop()

        def pump() -> None:
            from docker.utils.socket import frames_iter

            readers = {1: self.stdout, 2: self.stderr}
            try:
                for stream, chunk in frames_iter(sock, tty=False):
                    if chunk:
                        loop.call_soon_threadsafe(readers[stream].queue.put_nowait, bytes(chunk))
            finally:
                for reader in readers.values():
                    loop.call_soon_threadsafe(reader.queue.put_nowait, None)

        threading.Thread(target=pump, daemon=True).start()

    async def wait(self) -> int:
        try:
            while (info := await asyncio.to_thread(client().api.exec_inspect, self.exec_id))["Running"]:
                self.box.check_running()
                await asyncio.sleep(0.1)
        except docker.errors.NotFound as exc:
            raise VercelError(*STOPPED) from exc
        self.box.check_running()
        return int(info["ExitCode"] if info["ExitCode"] is not None else -1)


class DockerSandbox:
    """The parts of a Sandbox handle and of its one session that HostedManager uses."""

    def __init__(self, world: DockerVercel, name: str, until: float) -> None:
        self.world, self.name, self.id, self.until = world, name, f"sbx_{name}", until
        self.current_session = self

    def check_running(self) -> None:
        if time.monotonic() >= self.until:
            raise VercelError(*STOPPED)

    async def create_command(
        self, command: str, args: list[str], *, cwd: str, env: dict[str, str], sudo: bool, stdin: Any = None
    ) -> _Command:
        assert sudo
        self.check_running()

        def start() -> tuple[str, Any, Any]:
            api = client().api
            made = api.exec_create(
                self.name,
                [command, *args],
                user="root",
                workdir=cwd,
                environment=env,
                stdin=stdin is not None,
            )
            sock = api.exec_start(made["Id"], socket=True)
            return made["Id"], sock, getattr(sock, "_sock", sock)

        try:
            exec_id, sock, raw = await asyncio.to_thread(start)
        except (docker.errors.NotFound, docker.errors.APIError) as exc:
            raise VercelError(*STOPPED) from exc
        return _Command(self, exec_id, sock, raw, stdin is not None)

    async def run_command(self, command: str, args: list[str], *, sudo: bool, capture_output: bool) -> Any:
        self.check_running()
        box = await asyncio.to_thread(client().containers.get, self.name)
        done = await asyncio.to_thread(box.exec_run, [command, *args], user="root")
        return SimpleNamespace(returncode=done.exit_code, stdout=done.output, stderr=b"")

    async def extend_execution_time_limit(self, seconds: int) -> None:
        self.check_running()
        self.until += seconds

    async def stop(self) -> None:
        self.until = 0.0

        def remove() -> None:
            with contextlib.suppress(docker.errors.NotFound):
                client().containers.get(self.name).remove(force=True)

        await asyncio.to_thread(remove)

    async def destroy(self) -> None:
        await self.stop()
        self.world.sandboxes.pop(self.name, None)


class DockerVercel:
    """The parts of vercel.sandbox.SandboxClient that HostedManager uses."""

    def __init__(self) -> None:
        self.sandboxes: dict[str, DockerSandbox] = {}
        self.policies: list[Any] = []

    async def get_sandbox(self, *, name: str) -> DockerSandbox:
        if name not in self.sandboxes:
            raise VercelError(404, "not_found")
        return self.sandboxes[name]

    async def query_sandboxes(self, *, query: Any, page_size: int) -> AsyncIterator[Any]:
        for name in list(self.sandboxes):
            if name.startswith(query.name_prefix):
                yield self.sandboxes[name]

    async def fork_sandbox(self, *, source_sandbox: str, name: str, mounts: dict[str, str], **o: Any) -> Any:
        assert o["persistent"] is False
        self.policies.append(o["network_policy"])
        ((path, drive),) = mounts.items()

        def run() -> None:
            if client().containers.list(filters={"volume": drive}):
                raise VercelError(409, "drive_attached")
            client().containers.run(
                IMAGE,
                # Vercel's machine may use its control groups; Docker mounts them read-only.
                ["sh", "-c", "mount -o remount,rw /sys/fs/cgroup; exec sleep infinity"],
                name=name,
                detach=True,
                init=True,
                privileged=True,  # root has a whole machine at Vercel; the commands of a test run as `agent`
                cgroupns="private",
                volumes={drive: {"bind": path, "mode": "rw"}},
                labels={LABEL: "1", "app": o["tags"]["app"], "drive": drive},
            )

        await asyncio.to_thread(run)
        box = DockerSandbox(self, name, time.monotonic() + o["execution_time_limit"])
        self.sandboxes[name] = box
        return box

    # ------------------------------------------------------------------ drives
    def _drive(self, volume: Any) -> Any:
        used = client().containers.list(filters={"volume": volume.name})
        return SimpleNamespace(
            name=volume.name,
            current_sandbox_name=used[0].name if used else None,
            updated_at=time.time() * 1000,
        )

    async def get_drive(self, *, name_or_id: str) -> Any:
        try:
            volume = await asyncio.to_thread(client().volumes.get, name_or_id)
        except docker.errors.NotFound as exc:
            raise VercelError(404, "not_found") from exc
        return await asyncio.to_thread(self._drive, volume)

    async def get_or_create_drive(self, *, name: str, region: str, max_size_bytes: int) -> tuple[Any, bool]:
        volume = await asyncio.to_thread(client().volumes.create, name=name, labels={LABEL: "1"})
        return await asyncio.to_thread(self._drive, volume), True

    async def query_drives(self, *, page_size: int) -> AsyncIterator[Any]:
        for volume in await asyncio.to_thread(client().volumes.list, filters={"label": LABEL}):
            yield await asyncio.to_thread(self._drive, volume)

    async def delete_drive(self, *, name: str) -> None:
        try:
            await asyncio.to_thread(client().volumes.get(name).remove, force=True)
        except docker.errors.NotFound as exc:
            raise VercelError(404, "not_found") from exc
        except docker.errors.APIError as exc:
            raise VercelError(409, "drive_attached") from exc


class TestBook(Book):
    """The real one, except for projects that a test made without a row in the database: each has an owner of its own."""

    __test__ = False

    async def owner(self, volume: str) -> str | None:
        try:
            found = await super().owner(volume)
        except Exception:  # a test without a database
            found = None
        return found or volume.removeprefix("ca_ws_").upper()

    async def projects(self, owner: str) -> int:
        try:
            return await super().projects(owner)
        except Exception:
            return 0

    async def check(self, owner: str) -> None:
        return None


_shared: HostedManager | None = None


def make_manager() -> SandboxManager:
    """The manager the sandbox tests use: Docker, or with TEST_SANDBOX=vercel the hosted one on DockerVercel. That one is
    shared, as in the app: two of them would take a visitor's drive from each other."""
    global _shared
    if not HOSTED:
        return SandboxManager()
    if _shared is not None:
        return _shared

    async def no_figures() -> list[dict[str, Any]]:
        return []

    settings = Settings(
        SANDBOX_BACKEND="vercel",
        VERCEL_TOKEN="t",
        VERCEL_TEAM_ID="team",
        VERCEL_PROJECT_ID="prj",
        VERCEL_MAX_DRIVES=1000,
    )
    _shared = HostedManager(settings, client=DockerVercel(), book=TestBook(settings))
    _shared._figures = no_figures  # type: ignore[method-assign]
    return _shared


async def session_volumes(manager: SandboxManager, session_id: str) -> list[str]:
    """The project volume a session's sandbox is on, or [] when the session has no sandbox (any more)."""

    def docker_mounts() -> list[str]:
        try:
            c = manager.client.containers.get(session_container_name(session_id))
        except docker.errors.NotFound:
            return []
        return [str(m.get("Name")) for m in c.attrs.get("Mounts", []) if m.get("Type") == "volume"]

    def hosted_slots() -> list[str]:
        find = f"cd /ca && ls -d */home/{session_id.lower()} | cut -d/ -f1"
        found: list[str] = []
        for c in client().containers.list(
            filters={"label": [LABEL, f"app={manager.settings.SANDBOX_PREFIX}"]}
        ):
            found += c.exec_run(["sh", "-c", find], user="root", stderr=False).output.decode().split()
        return found

    return await asyncio.to_thread(hosted_slots if HOSTED else docker_mounts)
