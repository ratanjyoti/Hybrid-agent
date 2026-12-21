"""Workspace paths (AUTH-SECURITY-02) and the project file list for the @ picker on Home (ask-chat-03).

The API's `_rel()` normalises a path before it checks it, and the sandbox's fileops.py refuses reads and listings
inside .git as well as writes. fileops.py is loaded from sandbox/agent-tools when it is mounted (see
test_sandbox_parts.py).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from app.api import workspace
from app.api.workspace import FileSaveIn, PathIn, _rel
from app.core.errors import AppError


@pytest.mark.parametrize(
    "path",
    [
        ".git",
        "./.git",
        ".//.git",
        "./.git/config",
        ".git/",
        "sub/.git/config",
        "a/./.git/HEAD",
        "src/../.git",
        "..",
        "../etc/passwd",
        "src/../../x",
        "/etc/passwd",
        "\\.git\\config",
        ".\\.git",
        "a\x00b",
        "x" * 1001,
    ],
)
def test_rel_refuses_git_absolute_and_escapes(path: str) -> None:
    with pytest.raises(AppError) as err:
        _rel(path)
    assert err.value.status == 400 and err.value.code == "path_outside"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("", "."),
        (".", "."),
        ("./", "."),
        ("  src/app.py ", "src/app.py"),
        ("./src//app.py", "src/app.py"),
        ("src\\app.py", "src/app.py"),
        (".github/workflows/ci.yml", ".github/workflows/ci.yml"),
        (".gitignore", ".gitignore"),
        ("docs/.git-notes.md", "docs/.git-notes.md"),
    ],
)
def test_rel_normalises_paths_inside_the_worktree(path: str, expected: str) -> None:
    assert _rel(path) == expected


def test_request_bodies_use_the_same_check() -> None:
    assert PathIn(path="./src/a.py").path == "src/a.py"
    assert FileSaveIn(path=".//b.txt", content="x").path == "b.txt"
    with pytest.raises(AppError):
        FileSaveIn(path="./.git/config", content="x")


# ------------------------------------------------------------------ project file list (ask-chat-03)
class _Db:
    closed = False

    async def close(self) -> None:
        self.closed = True


async def test_project_files_asks_the_worker_for_the_default_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    project = SimpleNamespace(id="p1", owner_id="u1", status="ready", default_branch="trunk")

    async def owned(db: Any, user_id: str, project_id: str) -> Any:
        assert (user_id, project_id) == ("u1", "p1")
        return project

    async def call(op: str, args: dict[str, Any], timeout_s: float = 30.0) -> Any:
        calls.append((op, args))
        return {"files": ["README.md", "src/app.py"], "truncated": False}

    monkeypatch.setattr(workspace, "get_owned_project", owned)
    monkeypatch.setattr(workspace, "_call", call)
    db = _Db()
    out = await workspace.list_project_files("p1", db, SimpleNamespace(id="u1"))  # type: ignore[arg-type]
    assert out == {"files": ["README.md", "src/app.py"], "truncated": False}
    assert calls == [("project_files", {"project_id": "p1", "branch": "trunk"})]
    assert db.closed  # the connection goes back before the worker call


async def test_project_files_needs_a_ready_project(monkeypatch: pytest.MonkeyPatch) -> None:
    async def owned(db: Any, user_id: str, project_id: str) -> Any:
        return SimpleNamespace(id="p1", status="importing", default_branch="main")

    async def call(op: str, args: dict[str, Any], timeout_s: float = 30.0) -> Any:
        raise AssertionError("no worker call for a project that is not ready")

    monkeypatch.setattr(workspace, "get_owned_project", owned)
    monkeypatch.setattr(workspace, "_call", call)
    with pytest.raises(AppError) as err:
        await workspace.list_project_files("p1", _Db(), SimpleNamespace(id="u1"))  # type: ignore[arg-type]
    assert err.value.status == 409 and err.value.code == "project_not_ready"


def test_project_files_route_is_registered() -> None:
    routes = {(r.path, tuple(sorted(r.methods or ()))) for r in workspace.router.routes}  # type: ignore[attr-defined]
    assert ("/projects/{project_id}/files", ("GET",)) in routes


# ------------------------------------------------------------------ fileops.py inside the sandbox
FILEOPS = Path(__file__).resolve().parents[2].parent / "sandbox" / "agent-tools" / "fileops.py"


@pytest.fixture
def fileops() -> ModuleType:
    if not FILEOPS.exists():
        pytest.skip("sandbox/agent-tools is not mounted (mount ./sandbox at /sandbox to run this)")
    spec = importlib.util.spec_from_file_location("ca_fileops_paths", FILEOPS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".git").write_text("gitdir: /workspace/repo/.git/worktrees/s1\n", newline="\n")
    (tmp_path / "sub" / ".git").mkdir(parents=True)
    (tmp_path / "sub" / ".git" / "config").write_text("[core]\n", newline="\n")
    (tmp_path / "sub" / "notes.md").write_text("# notes\n", newline="\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print(1)\n", newline="\n")
    return tmp_path


@pytest.mark.parametrize("op", ["read", "read_raw"])
@pytest.mark.parametrize("path", [".git", "./.git", ".//.git", "sub/.git/config", "src/../sub/.git/config"])
def test_fileops_reads_refuse_git(fileops: ModuleType, repo: Path, op: str, path: str) -> None:
    rep = fileops.handle({"op": op, "root": str(repo), "path": path})
    assert rep == {"ok": False, "error": "protected_path", "message": "Files inside .git are not shown"}


@pytest.mark.parametrize("op", ["list_dir", "children"])
@pytest.mark.parametrize("path", ["sub/.git", "./sub/.git", "sub//.git/"])
def test_fileops_listings_refuse_git(fileops: ModuleType, repo: Path, op: str, path: str) -> None:
    rep = fileops.handle({"op": op, "root": str(repo), "path": path})
    assert rep["ok"] is False and rep["error"] == "protected_path"


def test_fileops_still_reads_and_lists_the_project(fileops: ModuleType, repo: Path) -> None:
    raw = fileops.handle({"op": "read_raw", "root": str(repo), "path": "./src/app.py"})
    assert raw["ok"] and raw["content"] == "print(1)\n" and raw["path"] == "src/app.py"
    read = fileops.handle({"op": "read", "root": str(repo), "path": "src/app.py"})
    assert read["ok"] and read["content"] == "1\tprint(1)"
    tree = fileops.handle({"op": "children", "root": str(repo), "path": "."})
    assert tree["ok"] and {c["name"] for c in tree["children"]} == {"src", "sub"}  # not the .git pointer file
    sub = fileops.handle({"op": "children", "root": str(repo), "path": "sub"})
    assert sub["ok"] and [c["path"] for c in sub["children"]] == ["sub/notes.md"]
    write = fileops.handle({"op": "write", "root": str(repo), "path": "sub/.git/x", "content": "y"})
    assert write["error"] == "protected_path"
