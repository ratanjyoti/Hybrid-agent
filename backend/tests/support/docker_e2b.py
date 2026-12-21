"""A stand-in for `e2b.AsyncSandbox` on the local Docker engine, so HostedManager runs the real sandbox image without an
E2B account (ADR 0048). It covers the calls HostedManager makes, with E2B's names, arguments and errors.

Not covered, because only E2B itself can show it: the domain rules (recorded, not applied), resume times, plan limits.
Build the image first: docker build -t coding-agent-sandbox-e2b:latest -f sandbox/e2b.Dockerfile sandbox
"""

from __future__ import annotations

import asyncio
import io
import os
import posixpath
import tarfile
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import docker
import docker.errors
from e2b import CommandExitException, SandboxNotFoundException
from e2b.exceptions import SandboxNotRunningException

from app.core.ids import new_id
from app.core.settings import Settings
from app.sandbox.hosted import HostedManager
from app.sandbox.manager import SandboxManager, session_container_name

IMAGE = os.environ.get("TEST_E2B_IMAGE", "coding-agent-sandbox-e2b:latest")
LABEL = "ca-e2b-test"
HOSTED = os.environ.get("TEST_SANDBOX") == "e2b"
_client: docker.DockerClient | None = None


def client() -> docker.DockerClient:
    global _client
    if _client is None:
        _client = docker.from_env(timeout=120)
    return _client


class _Handle:
    def __init__(self, box: DockerE2B, exec_id: str, pidfile: str, on_stdout: Any, on_stderr: Any) -> None:
        self.box, self.exec_id, self.pidfile = box, exec_id, pidfile
        self.queue: asyncio.Queue[tuple[str, bytes] | None] = asyncio.Queue()
        self.callbacks = {"stdout": on_stdout, "stderr": on_stderr}
        loop = asyncio.get_running_loop()

        def pump() -> None:
            try:
                for pair in client().api.exec_start(exec_id, stream=True, demux=True):
                    for name, chunk in zip(("stdout", "stderr"), pair, strict=True):
                        if chunk:
                            loop.call_soon_threadsafe(self.queue.put_nowait, (name, chunk))
            finally:
                loop.call_soon_threadsafe(self.queue.put_nowait, None)

        threading.Thread(target=pump, daemon=True).start()
        self._wait = asyncio.create_task(self._events())

    async def _events(self) -> int:
        while (item := await self.queue.get()) is not None:
            done = self.callbacks[item[0]](item[1].decode("utf-8", "replace"))
            if asyncio.iscoroutine(done):
                await done
        info = await asyncio.to_thread(client().api.exec_inspect, self.exec_id)
        return int(info["ExitCode"] if info["ExitCode"] is not None else -1)

    async def wait(self) -> Any:
        code = await self._wait
        if self.box.is_paused():
            raise SandboxNotRunningException("the sandbox was paused")
        if code != 0:
            raise CommandExitException(stdout=None, stderr=None, exit_code=code, error=None)
        return SimpleNamespace(exit_code=0)

    async def kill(self) -> bool:
        c = await asyncio.to_thread(client().containers.get, self.box.sandbox_id)
        script = f"kill -9 $(cat {self.pidfile})"
        done = await asyncio.to_thread(c.exec_run, ["sh", "-c", script], user="root")
        return bool(done.exit_code == 0)

    async def disconnect(self) -> None:
        self._wait.cancel()


class _Commands:
    def __init__(self, box: DockerE2B) -> None:
        self.box = box

    async def run(self, cmd: str, **o: Any) -> _Handle:
        assert o["background"] and o["timeout"] == 0 and o["retain_output"] is False
        self.box.check_running()
        pidfile = f"/run/fake-{new_id()}"  # every step up to the command itself is an exec, so the pid stays the same
        created = await asyncio.to_thread(
            client().api.exec_create,
            self.box.sandbox_id,
            ["sh", "-c", f'echo $$ >{pidfile}; exec "$@"', "fake", *o["shell"], cmd],
            user=o["user"],
            workdir=o["cwd"],
            environment=o["envs"],
        )
        return _Handle(self.box, created["Id"], pidfile, o["on_stdout"], o["on_stderr"])


def _uid(c: Any, user: str) -> int:
    for _ in range(5):  # on a busy engine Docker sometimes returns no output
        if out := c.exec_run(["id", "-u", user]).output.strip():
            return int(out)
    raise RuntimeError(f"no user id for {user}")


class _Files:
    def __init__(self, box: DockerE2B) -> None:
        self.box = box

    async def write(self, path: str, data: Any, user: str = "agent", request_timeout: float = 60) -> None:
        self.box.check_running()
        raw = data if isinstance(data, bytes) else data.read()

        def put() -> None:
            c = client().containers.get(self.box.sandbox_id)
            uid = _uid(c, user)
            c.exec_run(["mkdir", "-p", posixpath.dirname(path)], user=user)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                info = tarfile.TarInfo(posixpath.basename(path))
                info.size, info.uid, info.gid, info.mode = len(raw), uid, uid, 0o644
                tar.addfile(info, io.BytesIO(raw))
            c.put_archive(posixpath.dirname(path), buf.getvalue())

        await asyncio.to_thread(put)


class _Pager:
    def __init__(self, metadata: dict[str, str]) -> None:
        self.metadata, self.has_next = metadata, True

    async def next_items(self) -> list[Any]:
        self.has_next = False
        labels = [LABEL, *(f"e2b.{k}={v}" for k, v in self.metadata.items())]
        found = await asyncio.to_thread(client().containers.list, all=True, filters={"label": labels})
        return [
            SimpleNamespace(sandbox_id=c.id, started_at=datetime.fromisoformat(c.labels["e2b-started"]))
            for c in found
        ]


class DockerE2B:
    """The parts of e2b.AsyncSandbox that HostedManager uses. A paused sandbox is a paused container."""

    until: dict[str, float] = {}  # noqa: RUF012  (one record for every object of the same sandbox, as at E2B)
    networks: list[dict[str, Any]] = []  # noqa: RUF012

    def __init__(self, sandbox_id: str) -> None:
        self.sandbox_id = sandbox_id
        self.commands, self.files = _Commands(self), _Files(self)

    def is_paused(self) -> bool:
        c = client().containers.get(self.sandbox_id)
        if c.status == "running" and time.monotonic() >= self.until.get(self.sandbox_id, 0.0):
            c.pause()
            return True
        return bool(c.status == "paused")

    def check_running(self) -> None:
        try:
            if self.is_paused():
                raise SandboxNotRunningException("The sandbox is paused")
        except docker.errors.NotFound as exc:
            raise SandboxNotFoundException("not found") from exc

    @classmethod
    async def create(cls, template: str, *, timeout: int, metadata: dict[str, str], **o: Any) -> DockerE2B:
        assert o["lifecycle"]["on_timeout"] == "pause" and o["api_key"]
        cls.networks.append(o["network"])
        labels = {LABEL: "1", "e2b-started": datetime.now(UTC).isoformat()}
        c = await asyncio.to_thread(
            client().containers.run,
            IMAGE,
            ["sleep", "infinity"],
            detach=True,
            init=True,
            cap_add=["SYS_ADMIN"],  # E2B's root has a whole machine; this one may only mount
            security_opt=["apparmor=unconfined"],
            labels={**labels, **{f"e2b.{k}": v for k, v in metadata.items()}},
        )
        cls.until[c.id] = time.monotonic() + timeout
        return cls(c.id)

    @classmethod
    def list(cls, *, query: Any, limit: int | None = None, api_key: str) -> _Pager:
        return _Pager(query.metadata)

    @classmethod
    async def connect(cls, sandbox_id: str, *, timeout: int, api_key: str) -> DockerE2B:
        def resume() -> None:
            try:
                c = client().containers.get(sandbox_id)
            except docker.errors.NotFound as exc:
                raise SandboxNotFoundException("not found") from exc
            if c.status == "paused":
                c.unpause()

        await asyncio.to_thread(resume)
        cls.until[sandbox_id] = max(cls.until.get(sandbox_id, 0.0), time.monotonic() + timeout)
        return cls(sandbox_id)

    @staticmethod
    async def kill(sandbox_id: str, *, api_key: str) -> bool:
        await asyncio.to_thread(client().containers.get(sandbox_id).remove, force=True)
        return True

    async def pause(self) -> bool:
        await asyncio.to_thread(client().containers.get(self.sandbox_id).pause)
        self.until[self.sandbox_id] = 0.0
        return True

    async def set_timeout(self, timeout: int) -> None:
        self.until[self.sandbox_id] = time.monotonic() + timeout

    async def update_network(self, network: dict[str, Any]) -> None:
        self.networks.append(network)


def make_manager() -> SandboxManager:
    """The manager the sandbox tests use: Docker, or with TEST_SANDBOX=e2b the hosted one on DockerE2B."""
    if not HOSTED:
        return SandboxManager()
    return HostedManager(Settings(SANDBOX_BACKEND="e2b", E2B_API_KEY="test-key"), sdk=DockerE2B)


async def session_volumes(manager: SandboxManager, session_id: str) -> list[str]:
    """The project volume a session's sandbox is on, or [] when the session has no sandbox (any more)."""

    def docker_mounts() -> list[str]:
        try:
            c = manager.client.containers.get(session_container_name(session_id))
        except docker.errors.NotFound:
            return []
        return [str(m.get("Name")) for m in c.attrs.get("Mounts", []) if m.get("Type") == "volume"]

    def hosted_slots() -> list[str]:
        found = client().containers.list(
            filters={"label": [LABEL, f"e2b.app={manager.settings.SANDBOX_PREFIX}"]}
        )
        slot = ["test", "-d", f"/var/lib/ca/{session_id.lower()}/home"]
        return [c.labels["e2b.volume"] for c in found if c.exec_run(slot, user="root").exit_code == 0]

    return await asyncio.to_thread(hosted_slots if HOSTED else docker_mounts)
