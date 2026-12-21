"""Unit tests for the sandbox layer without Docker: workspace git steps, push isolation, maintenance containers, exec
restarts, put_files folders, Undo, and the sandbox's fileops.py (loaded from sandbox/agent-tools when it is there)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import io
import re
import tarfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import docker.errors
import pytest

from app.core.settings import Settings
from app.sandbox import session_ops
from app.sandbox.manager import ExecResult, SandboxError, SandboxManager, worktree_path
from app.sandbox.output import CUT_LINE_MARKER
from app.sandbox.secret_files import SECRET_PATHSPECS
from app.sandbox.workspace import Workspace, checkpoint_ref

PID = "01PROJECT0000000000000000A"
SID = "01SESSION0000000000000000B"
WT = worktree_path(SID)


class FakeContainer:
    def __init__(self, name: str) -> None:
        self.name = name
        self.id = name
        self.archives: list[tuple[str, bytes]] = []

    def put_archive(self, path: str, data: bytes) -> bool:
        self.archives.append((path, data))
        return True


Reply = Callable[[str], ExecResult | None]


class FakeManager:
    """Stands in for SandboxManager under Workspace: records every command, answers through `reply`."""

    def __init__(self, reply: Reply | None = None) -> None:
        self.reply = reply
        self.created: dict[str, str | None] = {}  # container name -> network
        self.removed: list[str] = []
        self.ended: list[str] = []
        self.calls: list[tuple[str, list[str], str | None, dict[str, str] | None]] = []

    async def ensure_volume(self, project_id: str) -> str:
        return f"ca_ws_{project_id.lower()}"

    async def ensure_container(self, name: str, **kwargs: Any) -> FakeContainer:
        await asyncio.sleep(0)  # let concurrent operations interleave
        self.created[name] = kwargs.get("network")
        return FakeContainer(name)

    async def remove_container(self, name: str) -> None:
        self.removed.append(name)

    async def end_session(self, container: FakeContainer, session_id: str) -> None:
        self.ended.append(session_id)

    async def exec(
        self,
        container: FakeContainer,
        cmd: list[str],
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        **_: Any,
    ) -> ExecResult:
        self.calls.append((container.name, cmd, workdir, env))
        await asyncio.sleep(0)
        script = cmd[2] if cmd[:2] == ["bash", "-c"] else " ".join(cmd)
        return (self.reply(script) if self.reply else None) or ExecResult(0, "")

    async def sh(
        self, container: FakeContainer, script: str, *, check: bool = True, **kwargs: Any
    ) -> ExecResult:
        res = await self.exec(container, ["bash", "-c", script], **kwargs)
        if check and res.exit_code != 0:
            raise SandboxError("command_failed", res.stderr or "failed")
        return res

    def scripts(self, container: str | None = None) -> list[str]:
        return [
            c[1][2] if c[1][:2] == ["bash", "-c"] else " ".join(c[1])
            for c in self.calls
            if container in {None, c[0]}
        ]


def _workspace(reply: Reply | None = None) -> tuple[Workspace, FakeManager]:
    m = FakeManager(reply)
    return Workspace(m, PID), m  # type: ignore[arg-type]


# ------------------------------------------------------------------ checkpoints (finding: Undo wiped the task before)


class Git:
    """A tiny model of the worktree's git state, enough for checkpoint() and undo()."""

    def __init__(self) -> None:
        self.head = "b" * 40  # the session base
        self.base = "b" * 40
        self.dirty = False
        self.refs: dict[str, str] = {}
        self.n = 0

    def commit(self) -> str:
        self.n += 1
        self.head = hashlib.sha1(str(self.n).encode()).hexdigest()
        return self.head

    def reply(self, script: str) -> ExecResult | None:
        if script.startswith("git status --porcelain"):
            return ExecResult(0, " M a.py\n" if self.dirty else "")
        if script.startswith("git commit"):
            self.commit()
            self.dirty = False
            return ExecResult(0, "")
        if script == "git rev-parse HEAD":
            return ExecResult(0, self.head + "\n")
        if script.startswith("git merge-base"):
            return ExecResult(0, self.base + "\n")
        if m := re.match(r"git rev-parse -q --verify '?(\S+?)\^\{commit\}'?$", script):
            ref = self.refs.get(m.group(1))
            return ExecResult(0, ref + "\n") if ref else ExecResult(1, "")
        if m := re.match(r"git update-ref (\S+) (\S+)$", script):
            self.refs[m.group(1)] = self.head if m.group(2) == "HEAD" else m.group(2)
            return ExecResult(0, "")
        if m := re.match(r"git reset -q --hard (\S+)$", script):
            self.head = m.group(1)
            return ExecResult(0, "")
        return None


async def test_checkpoint_counts_commits_the_agent_made_itself() -> None:
    git = Git()
    ws, _ = _workspace(git.reply)
    c = FakeContainer("ca-sbx-x")
    ref = checkpoint_ref(SID)

    assert await ws.checkpoint(c, SID, "agent: nothing") is None  # clean, still at the base
    assert ref not in git.refs

    agent_commit = git.commit()  # the agent ran `git commit` itself: clean tree, HEAD moved
    assert await ws.checkpoint(c, SID, "agent: task 1") == agent_commit
    assert git.refs[ref] == agent_commit
    assert await ws.checkpoint(c, SID, "agent: task 2") is None  # nothing new since that checkpoint

    git.dirty = True  # the usual case: uncommitted work is committed
    first = await ws.checkpoint(c, SID, "agent: task 3")
    assert first is not None and first != agent_commit and git.refs[ref] == first

    again = git.commit()
    assert await ws.checkpoint(c, SID, "agent: task 4") == again

    await ws.undo(c, SID, first)  # Undo moves the record back too
    assert git.head == first and git.refs[ref] == first
    assert await ws.checkpoint(c, SID, "agent: no change") is None


class _Db:
    def __init__(self, tasks: list[Any]) -> None:
        self.tasks = tasks
        self.committed = False

    async def __aenter__(self) -> _Db:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def execute(self, _query: object) -> Any:
        return SimpleNamespace(scalars=lambda: iter(self.tasks))

    async def commit(self) -> None:
        self.committed = True


class _Events:
    def __init__(self, _sid: str) -> None:
        pass

    async def emit(self, *_: object) -> None:
        return None


def _task(seq: int, checkpoint: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"t{seq}",
        seq=seq,
        title=f"task {seq}",
        status="passed" if checkpoint else "failed",
        checkpoint_commit=checkpoint,
        ended_at=None,
        model_id="m",
        attempts=1,
        cost_usd=0,
    )


async def test_undo_drops_commits_after_the_last_checkpoint_not_the_task_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task that did not pass, where the agent committed itself: Undo goes back to the last checkpoint (task 1's),
    it does not also undo task 1."""
    git = Git()
    t1_commit = git.commit()
    git.refs[checkpoint_ref(SID)] = t1_commit
    git.commit()  # task 2 (failed): the agent's own commit, tree clean
    ws, m = _workspace(git.reply)
    t1, t2 = _task(1, t1_commit), _task(2, None)
    db = _Db([t2, t1])
    sb = session_ops.SessionSandbox(
        manager=m,  # type: ignore[arg-type]
        workspace=ws,
        container=FakeContainer("ca-sbx-x"),  # type: ignore[arg-type]
        root=WT,
        session_id=SID,
        project_id=PID,
        base_commit=git.base,
        default_branch="main",
        status="idle",
        allow_secrets=False,
    )

    async def open_sandbox(_sid: str) -> session_ops.SessionSandbox:
        return sb

    monkeypatch.setattr(session_ops, "open_sandbox", open_sandbox)
    monkeypatch.setattr(session_ops, "get_sessionmaker", lambda: lambda: db)
    monkeypatch.setattr(session_ops, "EventWriter", _Events)
    out = await session_ops.op_undo({"session_id": SID})
    assert out == {"reset_to": t1_commit, "task_id": "t2"}
    assert git.head == t1_commit and t2.status == "undone" and t1.status == "passed" and db.committed


# ------------------------------------------------------------------ push (finding: the token reached agent code)


async def test_push_runs_no_git_in_the_project_repository_and_keeps_the_token_out_of_argv() -> None:
    commit = "c" * 40

    def reply(script: str) -> ExecResult | None:
        return ExecResult(0, commit + "\n") if script == "git rev-parse HEAD" else None

    ws, m = _workspace(reply)
    session = FakeContainer("ca-sbx-x")
    token = "ghp_tok3n-value-123"
    out = await ws.push_branch(session, SID, "https://github.com/o/r.git", "agent/x", token)  # type: ignore[arg-type]
    assert out == commit

    # The commit is read in the session's own container; the push runs in a new networked maintenance container.
    assert m.calls[0][0] == "ca-sbx-x" and m.calls[0][2] == WT
    (push_name,) = m.created
    assert push_name.startswith(f"ca-imp-{PID.lower()}-") and m.created[push_name] == "bridge"
    push_calls = [c for c in m.calls if c[0] == push_name]
    assert len(push_calls) == 1
    _, cmd, _, env = push_calls[0]
    assert cmd[:2] == ["bash", "-c"]
    script, args = cmd[2], cmd[4:]
    assert args == ["https://github.com/o/r.git", commit, "agent/x", "sha1", "/workspace/repo/.git"]
    for part in ("git init -q --bare", "objects/info/alternates", "--no-verify", "core.hooksPath=/dev/null"):
        assert part in script
    assert "credential.helper= " in script
    assert "/workspace/.worktrees" not in script  # no git command in the agent's worktree or repository
    assert all(token not in a for c in m.calls for a in c[1])  # the token is never in argv
    assert env is not None and env["CA_GIT_TOKEN"] == token and env["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert m.removed == [push_name]


async def test_push_refuses_when_there_is_no_commit() -> None:
    ws, m = _workspace(lambda s: ExecResult(0, "HEAD\n") if s == "git rev-parse HEAD" else None)
    with pytest.raises(SandboxError) as err:
        await ws.push_branch(FakeContainer("ca-sbx-x"), SID, "https://github.com/o/r.git", "b")  # type: ignore[arg-type]
    assert err.value.code == "push_failed" and not m.created


# ------------------------------------------------------------------ maintenance containers (finding: one shared name)


async def test_maintenance_operations_get_their_own_container() -> None:
    commit = "d" * 40
    ws, m = _workspace(lambda s: ExecResult(0, commit) if s == "git rev-parse HEAD" else None)
    await asyncio.gather(
        ws.drop_session(SID),
        ws.push_branch(FakeContainer("ca-sbx-x"), SID, "https://github.com/o/r.git", "b"),  # type: ignore[arg-type]
        ws.drop_session("01SESSION0000000000000000C"),
    )
    assert len(m.created) == 3
    assert sorted(m.created.values(), key=str) == ["bridge", "none", "none"]
    assert sorted(m.removed) == sorted(m.created)  # each operation removed its own, and only its own
    assert sorted(m.ended) == sorted([SID, "01SESSION0000000000000000C"])  # a push does not end the session
    for name in m.created:  # every command of an operation ran in that operation's container
        assert m.scripts(name)
    # Without a container, close_import_container() removes what this object started and still holds.
    c = await ws._import_container(network="none")
    await ws.close_import_container()
    assert m.removed[-1] == c.name


# ------------------------------------------------------------------ pending_diff (finding: too few secrets left out)


async def test_pending_diff_leaves_out_secret_files_in_every_folder() -> None:
    ws, m = _workspace()
    await ws.pending_diff(FakeContainer("ca-sbx-x"), SID)  # type: ignore[arg-type]
    (script,) = m.scripts()
    for spec in SECRET_PATHSPECS:
        assert f"'{spec}'" in script
    assert "':!:*/.env'" in script and "':!:*/id_rsa*'" in script


# ------------------------------------------------------------------ SandboxManager with a fake Docker API


class FakeApi:
    def __init__(self, stopped: bool = False) -> None:
        self.stopped = stopped
        self.started: list[str] = []
        self.created: list[tuple[list[str], dict[str, Any]]] = []

    def exec_create(self, cid: str, cmd: list[str], **kwargs: Any) -> dict[str, str]:
        if self.stopped:
            raise docker.errors.APIError(
                "Container is not running", response=SimpleNamespace(status_code=409)
            )
        self.created.append((cmd, kwargs))
        return {"Id": f"e{len(self.created)}"}

    def start(self, cid: str) -> None:
        self.started.append(cid)
        self.stopped = False

    def exec_start(self, exec_id: str, **kwargs: Any) -> Any:
        if kwargs.get("stream"):
            return iter([(b"hello\n", None)])
        return (b"ok\n", b"")

    def exec_inspect(self, exec_id: str) -> dict[str, int]:
        return {"ExitCode": 0}


def _manager(api: FakeApi) -> SandboxManager:
    return SandboxManager(Settings(), client=SimpleNamespace(api=api))  # type: ignore[arg-type]


async def test_exec_starts_a_container_that_was_stopped_for_idleness() -> None:
    """A run waited for an approval longer than SANDBOX_IDLE_MINUTES; stop_idle() stopped its container meanwhile."""
    api = FakeApi(stopped=True)
    m = _manager(api)
    c = SimpleNamespace(id="cid", name="ca-sbx-x", labels={"ca.kind": "session"})
    res = await m.exec(c, ["true"])  # type: ignore[arg-type]
    assert res.exit_code == 0 and res.stdout == "ok\n" and api.started == ["cid"]

    api.stopped = True
    streamed = await m.exec_stream(c, "echo hello", timeout_s=10)  # type: ignore[arg-type]
    assert streamed.exit_code == 0 and streamed.stdout == "hello\n" and api.started == ["cid", "cid"]


async def test_exec_does_not_hide_other_docker_errors() -> None:
    class Gone(FakeApi):
        def exec_create(self, cid: str, cmd: list[str], **kwargs: Any) -> dict[str, str]:
            raise docker.errors.APIError("No such container", response=SimpleNamespace(status_code=404))

    api = Gone()
    with pytest.raises(docker.errors.APIError):
        await _manager(api).exec(SimpleNamespace(id="cid", name="n"), ["true"])  # type: ignore[arg-type]
    assert api.started == []


class DockerModel:
    """Like docker's Container: id and name come from attrs, so replacing attrs points it at another container."""

    def __init__(self, cid: str, name: str) -> None:
        self.attrs = {"Id": cid, "Name": f"/{name}"}
        self.status = "running"
        self.archives: list[str] = []

    @property
    def id(self) -> str:
        return self.attrs["Id"]

    @property
    def name(self) -> str:
        return self.attrs["Name"].lstrip("/")

    def put_archive(self, path: str, data: Any) -> bool:
        if self.id in GONE:
            raise docker.errors.NotFound("No such container")
        self.archives.append(path)
        return True

    def remove(self, force: bool = False) -> None:
        GONE.add(self.id)


GONE: set[str] = set()


class Containers:
    """containers.get/run of a Docker host where nothing exists until run() makes it."""

    def __init__(self) -> None:
        self.made: list[dict[str, Any]] = []
        self.by_name: dict[str, DockerModel] = {}

    def get(self, name: str) -> DockerModel:
        c = self.by_name.get(name)
        if c is None or c.id in GONE:
            raise docker.errors.NotFound("No such container")
        return c

    def run(self, **kwargs: Any) -> DockerModel:
        self.made.append(kwargs)
        c = DockerModel(f"cid{len(self.made)}", kwargs["name"])
        self.by_name[kwargs["name"]] = c
        return c


class GoneApi(FakeApi):
    def exec_create(self, cid: str, cmd: list[str], **kwargs: Any) -> dict[str, str]:
        if cid in GONE:
            raise docker.errors.NotFound("No such container")
        return super().exec_create(cid, cmd, **kwargs)


async def test_a_container_removed_under_a_running_turn_is_made_again() -> None:
    """Live 2026-12-14: a test run's janitor removed a live session's sandbox during its logic check; every later
    command failed with NotFound and the turn ended "failed: internal" (ADR 0035)."""
    containers, api = Containers(), GoneApi()
    m = SandboxManager(Settings(), client=SimpleNamespace(api=api, containers=containers))  # type: ignore[arg-type]
    c = await m.ensure_session_container("P1", "01SESSION0000000000000ABCDEF")
    assert c.id == "cid1"
    GONE.add("cid1")  # removed from outside

    res = await m.exec(c, ["true"])
    assert res.exit_code == 0 and c.id == "cid2"  # the same object now reaches the new container
    assert containers.made[1] == containers.made[0]  # same name, volume, labels and limits

    GONE.add("cid2")
    streamed = await m.exec_stream(c, "echo hello", timeout_s=10)
    assert streamed.stdout == "hello\n" and c.id == "cid3"

    GONE.add("cid3")
    await m.put_files(c, "/workspace", {"a.txt": b"x"})  # a copy with no exec before it
    assert c.id == "cid4" and c.archives == ["/workspace"]


async def test_a_container_removed_on_purpose_is_not_made_again() -> None:
    containers, api = Containers(), GoneApi()
    m = SandboxManager(Settings(), client=SimpleNamespace(api=api, containers=containers))  # type: ignore[arg-type]
    c = await m.ensure_session_container("P1", "01SESSION0000000000000GHIJKL")
    await m.remove_container(c.name)  # the session was deleted
    with pytest.raises(docker.errors.NotFound):
        await m.exec(c, ["true"])
    assert len(containers.made) == 1


async def test_put_files_makes_missing_folders_as_the_agent_user_first() -> None:
    """Docker's put_archive creates a missing parent folder as root, so the agent could not add or remove files there
    (a merge into a template project failed with "Permission denied")."""
    api = FakeApi()
    m = _manager(api)
    c = FakeContainer("ca-imp-x")
    files = {
        "README.md": b"# x\n",
        "src/mylib/__init__.py": b"",
        "tests/test_a.py": b"",
        "./src/mylib/b.py": b"",
    }
    await m.put_files(c, "/workspace/repo", files)  # type: ignore[arg-type]
    ((cmd, kwargs),) = api.created
    assert cmd == ["mkdir", "-p", "--", "src/mylib", "tests"]
    assert kwargs["user"] == "1000:1000" and kwargs["workdir"] == "/workspace/repo"
    ((dest, data),) = c.archives
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = tar.getmembers()
    assert dest == "/workspace/repo" and all(t.uid == 1000 and t.isfile() for t in members)

    flat = FakeApi()
    await _manager(flat).put_files(FakeContainer("c"), "/w", {"a.txt": b"x"})  # type: ignore[arg-type]
    assert flat.created == []  # nothing to make


# ------------------------------------------------------------------ fileops.py (runs inside the sandbox image)

FILEOPS = Path(__file__).resolve().parents[2].parent / "sandbox" / "agent-tools" / "fileops.py"


@pytest.fixture
def fileops() -> ModuleType:
    if not FILEOPS.exists():
        pytest.skip("sandbox/agent-tools is not mounted (mount ./sandbox at /sandbox to run this)")
    spec = importlib.util.spec_from_file_location("ca_fileops", FILEOPS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fileops_read_marks_a_cut_line(fileops: ModuleType, tmp_path: Path) -> None:
    long = "x" * 5000
    (tmp_path / "a.txt").write_text(f"short\n{long}\nend\n", newline="\n")
    rep = fileops.handle({"op": "read", "root": str(tmp_path), "path": "a.txt"})
    assert rep["ok"], rep
    lines = rep["content"].split("\n")
    assert lines[0] == "1\tshort" and lines[2] == "3\tend"
    assert lines[1] == "2\t" + "x" * 2000 + " [... 3000 more characters on this line]"
    assert CUT_LINE_MARKER.search(lines[1])  # the backend recognises the sandbox's marker
    assert fileops.cut_line("y" * 2000) == "y" * 2000
