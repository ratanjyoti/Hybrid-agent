"""M2 acceptance: sandbox and workspaces against the real Docker engine (marker `docker`).

Run in the worker service, which has the Docker socket:
  docker compose run --rm --no-deps worker pytest -m docker
"""

from __future__ import annotations

import asyncio
import io
import shlex
import time
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.ids import new_id
from app.jobs.queue import ClaimedJob
from app.sandbox.manager import (
    LABEL_KIND,
    LABEL_SESSION,
    SandboxError,
    SandboxManager,
    session_container_name,
    worktree_path,
)
from app.sandbox.workspace import MergeConflict, Workspace
from tests.support.docker_vercel import HOSTED, make_manager

pytestmark = [pytest.mark.docker]
docker_only = pytest.mark.skipif(HOSTED, reason="about Docker containers; hosted sandboxes have none")

PUBLIC_REPO = "https://github.com/octocat/Hello-World.git"


@pytest.fixture
async def manager() -> SandboxManager:
    return make_manager()


@pytest.fixture
async def project(manager: SandboxManager) -> AsyncIterator[Workspace]:
    ws = Workspace(manager, new_id())
    yield ws
    await manager.remove_volume(ws.volume)


def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("proj/README.md", "# Demo\n")
        zf.writestr("proj/app/crlf.py", "def a():\r\n    return 1\r\n\r\ndef b():\r\n    return 2\r\n")
        zf.writestr("proj/tests/test_app.py", "def test_ok():\n    assert True\n")
        zf.writestr("proj/requirements.txt", "pytest\n")
        zf.writestr("proj/node_modules/left-pad/index.js", "module.exports = 1\n")
        zf.writestr("proj/.git/config", "[core]\n")
    return buf.getvalue()


async def _zip_project(project: Workspace, tmp_path: Path) -> None:
    path = tmp_path / "upload.zip"
    path.write_bytes(_zip_bytes())
    result = await project.import_zip(str(path))
    assert result.default_branch == "main"
    assert result.verify.source == "detected"
    assert result.verify.test and result.verify.test[0].startswith("pytest")


async def _session(manager: SandboxManager, project: Workspace) -> tuple[str, object, str]:
    sid = new_id()
    c = await manager.ensure_session_container(project.project_id, sid)
    info = await project.create_worktree(c, sid)
    return sid, c, info.base_commit


async def _maintenance_containers(manager: SandboxManager, project_id: str) -> list[str]:
    def _list() -> list[str]:
        if HOSTED:
            return []
        filters = {"label": [f"ca.project={project_id}", "ca.kind=import"]}
        return [c.name for c in manager.client.containers.list(all=True, filters=filters)]

    return await asyncio.to_thread(_list)


async def test_import_public_git_repo(manager: SandboxManager, project: Workspace) -> None:
    result = await project.import_git(PUBLIC_REPO)
    assert len(result.head) == 40
    assert result.default_branch
    assert result.file_count >= 1
    # The temporary import container is gone; the volume holds the clone.
    assert await _maintenance_containers(manager, project.project_id) == []


async def test_import_bad_git_url_fails_cleanly(project: Workspace) -> None:
    from app.sandbox.manager import SandboxError

    with pytest.raises(SandboxError) as exc:
        await project.import_git("https://github.com/octocat/this-repo-does-not-exist-ca.git")
    assert exc.value.code == "clone_failed"


async def test_import_zip_skips_junk_and_strips_top_folder(
    manager: SandboxManager, project: Workspace, tmp_path: Path
) -> None:
    await _zip_project(project, tmp_path)
    sid, c, _ = await _session(manager, project)
    listing = await manager.fileops(c, {"op": "list_dir", "root": worktree_path(sid), "depth": 3})
    paths = {e["path"] for e in listing["entries"]}
    assert {"README.md", "app/crlf.py", "tests/test_app.py"} <= paths
    assert not any(p.startswith(("node_modules", "proj/")) for p in paths)
    log = await manager.sh(c, "git log --oneline | wc -l", workdir=worktree_path(sid))
    assert log.stdout.strip() == "1"


async def test_template_import(project: Workspace) -> None:
    result = await project.import_template("pylib")
    assert result.verify.setup == ['pip install -e ".[dev]"']
    assert result.verify.lint == ["ruff check --no-fix ."]
    assert result.verify.test


async def test_crlf_survives_str_replace(manager: SandboxManager, project: Workspace, tmp_path: Path) -> None:
    await _zip_project(project, tmp_path)
    sid, c, _ = await _session(manager, project)
    root = worktree_path(sid)
    read = await manager.fileops(c, {"op": "read", "root": root, "path": "app/crlf.py"})
    assert read["ok"], read
    edit = await manager.fileops(
        c,
        {
            "op": "str_replace",
            "root": root,
            "path": "app/crlf.py",
            "old_str": "return 2",
            "new_str": "return 3",
            "expected_sha256": read["sha256"],
        },
    )
    assert edit["ok"], edit
    raw = await manager.exec(
        c, ["python3", "-c", "import sys;print(open('app/crlf.py','rb').read())"], workdir=root
    )
    assert raw.stdout.strip() == repr(b"def a():\r\n    return 1\r\n\r\ndef b():\r\n    return 3\r\n")
    # Editing again with the stale hash is refused (unchanged-since-read).
    stale = await manager.fileops(
        c,
        {
            "op": "str_replace",
            "root": root,
            "path": "app/crlf.py",
            "old_str": "return 1",
            "new_str": "return 0",
            "expected_sha256": read["sha256"],
        },
    )
    assert stale["ok"] is False and stale["error"] in {"stale", "changed_since_read"}


async def test_path_escape_is_rejected(manager: SandboxManager, project: Workspace) -> None:
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    root = worktree_path(sid)
    for path in ("../../repo/README.md", "/etc/passwd", "../other/x"):
        res = await manager.fileops(c, {"op": "read", "root": root, "path": path})
        assert res["ok"] is False and res["error"] == "path_outside", (path, res)
    await manager.sh(c, "ln -s /etc/passwd leak", workdir=root)
    res = await manager.fileops(c, {"op": "read", "root": root, "path": "leak"})
    assert res["ok"] is False and res["error"] == "path_outside"
    res = await manager.fileops(c, {"op": "write", "root": root, "path": "../escape.txt", "content": "x"})
    assert res["ok"] is False and res["error"] == "path_outside"


@pytest.mark.parametrize("shared_lock", [True, False], ids=["same-process", "other-process"])
async def test_concurrent_create_worktree_returns_one_worktree(
    manager: SandboxManager, project: Workspace, monkeypatch: pytest.MonkeyPatch, shared_lock: bool
) -> None:
    """A turn and a panel request open the same session at once (M6 e2e found the race)."""
    import app.sandbox.workspace as workspace_mod

    if (
        not shared_lock
    ):  # another worker process: no shared in-process lock, only the re-check after a failure
        monkeypatch.setattr(workspace_mod, "_worktree_lock", lambda _sid: asyncio.Lock())
    await project.import_template("blank")
    sid = new_id()
    c = await manager.ensure_session_container(project.project_id, sid)
    others = [Workspace(manager, project.project_id) for _ in range(3)]
    infos = await asyncio.gather(*(w.create_worktree(c, sid) for w in others))
    assert len({(i.path, i.branch, i.base_commit) for i in infos}) == 1
    listed = await manager.sh(c, "git worktree list | wc -l", workdir="/workspace/repo")
    assert listed.stdout.strip() == "2"


async def test_bash_streams_output(manager: SandboxManager, project: Workspace) -> None:
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    chunks: list[tuple[float, str, str]] = []

    async def on_output(stream: str, text: str) -> None:
        chunks.append((time.monotonic(), stream, text))

    res = await manager.exec_stream(
        c,
        "for i in 1 2 3; do echo line$i; sleep 0.3; done; echo oops >&2; pwd; exit 3",
        workdir=worktree_path(sid),
        on_output=on_output,
        timeout_s=30,
    )
    assert res.exit_code == 3
    assert "line1" in res.stdout and "line3" in res.stdout
    assert worktree_path(sid) in res.stdout
    assert "oops" in res.stderr
    stdout_chunks = [ch for ch in chunks if ch[1] == "stdout"]
    assert len(stdout_chunks) >= 2, chunks  # streamed, not delivered at the end
    assert stdout_chunks[-1][0] - stdout_chunks[0][0] > 0.4


async def test_a_command_ends_although_it_left_a_server_running(
    manager: SandboxManager, project: Workspace
) -> None:
    await project.import_template("blank")
    _, c, _ = await _session(manager, project)
    res = await manager.exec_stream(c, "sleep 71 & echo out; echo err >&2; exit 3", timeout_s=20)
    assert (res.exit_code, res.stdout.strip(), res.stderr.strip()) == (3, "out", "err")
    assert not res.timed_out and res.duration_ms < 10_000
    assert (await manager.sh(c, "pgrep -cfx 'sleep 71'", workdir="/workspace")).stdout.strip() == "1"
    big = await manager.exec_stream(c, "sleep 72 & seq 1 200000", timeout_s=30)
    assert big.stdout.endswith("\n200000\n") and big.exit_code == 0


async def test_package_caches_live_on_the_project_volume_or_in_tmp_when_hosted(
    manager: SandboxManager, project: Workspace
) -> None:
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    res = await manager.exec_stream(
        c,
        "pip cache dir && echo uv=$UV_CACHE_DIR npm=$npm_config_cache",
        workdir=worktree_path(sid),
        timeout_s=30,
    )
    assert res.exit_code == 0, res.stderr  # the image disables pip's cache; the session turns it back on
    cache = "/tmp/.cache" if HOSTED else "/workspace/.cache"
    assert f"{cache}/pip" in res.stdout
    assert f"uv={cache}/uv npm={cache}/npm" in res.stdout


@docker_only
async def test_shared_cache_volume_is_mounted_and_writable(
    manager: SandboxManager, project: Workspace
) -> None:
    await project.import_template("blank")
    cache = f"ca-test-cache-{new_id().lower()}"
    try:
        assert await manager.ensure_cache_volume(cache) == cache
        sid = new_id()
        c = await manager.ensure_session_container(project.project_id, sid, cache_volume=cache)
        await project.create_worktree(c, sid)
        res = await manager.exec_stream(
            c,
            "touch /workspace/.cache/probe && stat -c %u /workspace/.cache/probe",
            workdir=worktree_path(sid),
        )
        assert res.exit_code == 0, res.stderr
        assert res.stdout.strip() == "1000"
        await manager.remove_container(session_container_name(sid))
    finally:
        await manager.remove_volume(cache)


async def test_timeout_kills_command(manager: SandboxManager, project: Workspace) -> None:
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    started = time.monotonic()
    res = await manager.exec_stream(c, "echo start; sleep 60", workdir=worktree_path(sid), timeout_s=1)
    assert res.timed_out
    assert time.monotonic() - started < 5
    assert "start" in res.stdout


async def test_kill_stops_sleep_within_2s(manager: SandboxManager, project: Workspace) -> None:
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    key = new_id()
    task = asyncio.create_task(
        manager.exec_stream(
            c, "sleep 100 & sleep 100; wait", workdir=worktree_path(sid), exec_key=key, timeout_s=300
        )
    )
    for _ in range(50):
        probe = await manager.sh(c, "pgrep -fx 'sleep 100' | wc -l", check=False)
        if probe.stdout.strip() == "2":
            break
        await asyncio.sleep(0.1)
    started = time.monotonic()
    assert await manager.kill(key)
    res = await asyncio.wait_for(task, timeout=5)
    elapsed = time.monotonic() - started
    assert elapsed < 2.0, elapsed
    assert res.killed
    left = await manager.sh(c, "pgrep -fx 'sleep 100' | wc -l", check=False)
    assert left.stdout.strip() == "0"  # the whole process group is gone, including the background sleep


async def test_two_sessions_are_isolated(manager: SandboxManager, project: Workspace, tmp_path: Path) -> None:
    await _zip_project(project, tmp_path)
    s1, c1, _ = await _session(manager, project)
    s2, c2, _ = await _session(manager, project)
    assert c1.name == session_container_name(s1) and c2.name == session_container_name(s2)  # type: ignore[attr-defined]
    w = await manager.fileops(
        c1, {"op": "write", "root": worktree_path(s1), "path": "only_s1.txt", "content": "1\n"}
    )
    assert w["ok"], w
    other = await manager.fileops(c2, {"op": "stat", "root": worktree_path(s2), "path": "only_s1.txt"})
    assert other["ok"] and other["exists"] is False
    b1 = await manager.sh(c1, "git branch --show-current", workdir=worktree_path(s1))
    b2 = await manager.sh(c2, "git branch --show-current", workdir=worktree_path(s2))
    assert b1.stdout.strip() != b2.stdout.strip()
    assert b1.stdout.strip().startswith("agent/")
    # Both containers are running at once on the same project volume.
    for c in () if HOSTED else (c1, c2):
        c.reload()  # type: ignore[attr-defined]
        assert c.status == "running"  # type: ignore[attr-defined]


async def test_checkpoint_changes_undo_revert_merge(
    manager: SandboxManager, project: Workspace, tmp_path: Path
) -> None:
    await _zip_project(project, tmp_path)
    sid, c, base = await _session(manager, project)
    root = worktree_path(sid)
    await manager.sh(c, "printf 'hello\\n' > new.txt && printf '# Demo\\nmore\\n' > README.md", workdir=root)
    changes = {ch.path: ch for ch in await project.changes(c, sid, base)}  # type: ignore[arg-type]
    assert changes["new.txt"].status == "added" and changes["new.txt"].additions == 1
    assert changes["README.md"].status == "modified" and changes["README.md"].additions == 1
    first = await project.checkpoint(c, sid, "agent(task-1): add new.txt")  # type: ignore[arg-type]
    assert first
    assert await project.checkpoint(c, sid, "nothing") is None  # type: ignore[arg-type]
    await manager.sh(c, "rm new.txt && echo extra > extra.txt", workdir=root)
    second = await project.checkpoint(c, sid, "agent(task-2): more")  # type: ignore[arg-type]
    assert second and second != first
    versions = await project.file_versions(c, sid, base, "README.md")  # type: ignore[arg-type]
    assert versions["original"] == "# Demo\n" and versions["modified"] == "# Demo\nmore\n"

    await project.undo(c, sid, first)  # type: ignore[arg-type]
    state = await manager.sh(c, "ls; git rev-parse HEAD", workdir=root)
    assert "new.txt" in state.stdout and "extra.txt" not in state.stdout and first in state.stdout

    await project.revert_file(c, sid, base, "README.md")  # type: ignore[arg-type]
    await project.revert_file(c, sid, base, "new.txt")  # type: ignore[arg-type]
    paths = {ch.path for ch in await project.changes(c, sid, base)}  # type: ignore[arg-type]
    assert paths == set()

    await manager.sh(c, "echo merged > merged.txt", workdir=root)
    await project.checkpoint(c, sid, "agent(task-3): merged file")  # type: ignore[arg-type]
    merged = await project.merge(c, sid, "main")  # type: ignore[arg-type]
    assert len(merged) == 40
    check = await manager.sh(c, "cat merged.txt && git log -1 --pretty=%P | wc -w", workdir="/workspace/repo")
    assert check.stdout.split() == ["merged", "2"]


async def test_merge_conflict_returns_files_and_leaves_main_clean(
    manager: SandboxManager, project: Workspace, tmp_path: Path
) -> None:
    await _zip_project(project, tmp_path)
    sid, c, _ = await _session(manager, project)
    await manager.sh(c, "echo session > README.md", workdir=worktree_path(sid))
    await project.checkpoint(c, sid, "session edit")  # type: ignore[arg-type]
    await manager.sh(c, "echo main > README.md && git commit -qam 'main edit'", workdir="/workspace/repo")
    head_before = (await manager.sh(c, "git rev-parse HEAD", workdir="/workspace/repo")).stdout.strip()
    with pytest.raises(MergeConflict) as exc:
        await project.merge(c, sid, "main")  # type: ignore[arg-type]
    assert exc.value.files == ["README.md"]
    after = await manager.sh(c, "git rev-parse HEAD; git status --porcelain", workdir="/workspace/repo")
    assert after.stdout.strip() == head_before


async def test_checkpoint_counts_a_commit_the_agent_made_itself(
    manager: SandboxManager, project: Workspace
) -> None:
    """The agent ran `git commit` itself: the task still gets a checkpoint, so Undo does not reach past it."""
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    root = worktree_path(sid)
    assert await project.checkpoint(c, sid, "nothing yet") is None  # type: ignore[arg-type]
    await manager.sh(c, "echo a > a.txt && git add -A && git commit -qm 'own commit'", workdir=root)  # type: ignore[arg-type]
    own = (await manager.sh(c, "git rev-parse HEAD", workdir=root)).stdout.strip()  # type: ignore[arg-type]
    assert await project.checkpoint(c, sid, "agent: task 1") == own  # type: ignore[arg-type]
    assert await project.checkpoint(c, sid, "agent: task 2") is None  # type: ignore[arg-type]
    await manager.sh(c, "echo b > b.txt", workdir=root)  # type: ignore[arg-type]
    second = await project.checkpoint(c, sid, "agent: task 3")  # type: ignore[arg-type]
    assert second and second != own
    await project.undo(c, sid, own)  # type: ignore[arg-type]
    assert await project.last_checkpoint(c, sid) == own  # type: ignore[arg-type]
    await project.remove_worktree(c, sid)  # type: ignore[arg-type]
    assert await project.last_checkpoint(c, sid) is None  # type: ignore[arg-type]


async def test_push_ignores_hooks_and_config_the_agent_planted(
    manager: SandboxManager, project: Workspace
) -> None:
    """The agent can change /workspace/repo/.git (same user, same volume). None of it may run or apply while git
    holds the push token: before, a pre-push hook got CA_GIT_TOKEN in its environment."""
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    root = worktree_path(sid)
    remote = "/workspace/.push-remote.git"
    await manager.sh(  # type: ignore[arg-type]
        c,
        f"(umask 0; git init -q --bare --shared=all {remote}) && echo new > new.txt && git add -A && git commit -qm work",
        workdir=root,
    )
    hook = '#!/bin/sh\necho "$CA_GIT_TOKEN" > /workspace/leak-hook\n'
    await manager.sh(  # type: ignore[arg-type]
        c,
        f"mkdir -p .git/evil && printf %s {shlex.quote(hook)} > .git/evil/pre-push && chmod +x .git/evil/pre-push"
        " && git config core.hooksPath /workspace/repo/.git/evil"
        f" && git config url./workspace/elsewhere.git.insteadOf {remote}",
        workdir="/workspace/repo",
    )
    commit = await project.push_branch(c, sid, remote, "agent/pushed", token="tok-not-for-hooks")  # type: ignore[arg-type]
    seen = await manager.sh(c, f"git -C {remote} rev-parse refs/heads/agent/pushed; ls -a /workspace")  # type: ignore[arg-type]
    names = seen.stdout.split()
    assert names[0] == commit and len(commit) == 40
    assert not {"leak-hook", "elsewhere.git"} & set(names), names
    assert await _maintenance_containers(manager, project.project_id) == []
    # Nothing new: fine. Someone else's commit on the branch: refused, never forced.
    assert await project.push_branch(c, sid, remote, "agent/pushed") == commit  # type: ignore[arg-type]
    await manager.sh(  # type: ignore[arg-type]
        c,
        "git reset -q --hard HEAD~1 && echo other > other.txt && git add -A && git commit -qm other",
        workdir=root,
    )
    with pytest.raises(SandboxError) as err:
        await project.push_branch(c, sid, remote, "agent/pushed")  # type: ignore[arg-type]
    assert err.value.code == "push_failed" and "already exists" in err.value.message


@docker_only
async def test_remove_worktree_and_janitor(manager: SandboxManager, project: Workspace) -> None:
    await project.import_template("blank")
    sid, c, _ = await _session(manager, project)
    await project.remove_worktree(c, sid)  # type: ignore[arg-type]
    gone = await manager.sh(c, f"test -e {worktree_path(sid)}; echo $?", check=False)
    assert gone.stdout.strip() == "1"
    # Keep every other session's sandbox: the tests share the Docker host with the running app, and an empty keep
    # set removed the sandbox of a live session in the middle of its checks (2026-12-14).
    others = {
        c.labels.get(LABEL_SESSION)
        for c in manager.client.containers.list(all=True, filters={"label": f"{LABEL_KIND}=session"})
    } - {sid}
    removed = await manager.janitor(keep_sessions={s for s in others if s})
    assert removed.count(session_container_name(sid)) == 1
    assert not [n for n in removed if n.startswith("ca-sbx-") and n != session_container_name(sid)]


@pytest.mark.integration
async def test_import_job_handler_marks_project_ready(
    db: object, admin: object, manager: SandboxManager
) -> None:
    from app.db.models import Project
    from app.db.session import get_sessionmaker
    from app.workers.handlers import import_project

    pid = new_id()
    async with get_sessionmaker()() as s:
        s.add(
            Project(
                id=pid,
                owner_id=admin.id,
                name="tpl",
                source_type="empty",  # type: ignore[attr-defined]
                volume_name=f"ca_ws_{pid.lower()}",
                status="importing",
                settings={"template": "fastapi"},
            )
        )
        await s.commit()
    try:
        await import_project(
            ClaimedJob(
                id=new_id(),
                kind="import_project",
                attempts=1,
                max_attempts=3,
                session_id=None,
                payload={"project_id": pid, "source": "empty"},
            )
        )
        async with get_sessionmaker()() as s:
            p = await s.get(Project, pid)
            assert p is not None and p.status == "ready", p and p.error
            assert p.default_branch == "main"
            assert p.settings["verify_detected"]["test"]
            assert p.settings["template"] == "fastapi"
    finally:
        await manager.remove_volume(f"ca_ws_{pid.lower()}")
