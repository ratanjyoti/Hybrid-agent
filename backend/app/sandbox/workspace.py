"""Workspace and git operations on a project volume (plan section 6).

Layout inside the volume (mounted at /workspace):
- /workspace/repo                       the main checkout (default branch)
- /workspace/.worktrees/<session_id>    one worktree per session, on branch agent/<short_id>
- /workspace/.import                    scratch space for uploads (removed after import)

Every operation is a command inside a sandbox container; the worker never touches user files directly.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import posixpath
import re
import shlex
import weakref
from dataclasses import dataclass
from typing import Any, Literal

from docker.models.containers import Container

from app.core.ids import new_id, short_id
from app.core.logging import get_logger, redact_text
from app.sandbox.detect import RepoSnapshot, VerifyConfig, detect, grow, merge_settings
from app.sandbox.manager import (
    LABEL_KIND,
    LABEL_PROJECT,
    REPO,
    WORKSPACE,
    SandboxError,
    SandboxManager,
    import_container_name,
    volume_name,
    worktree_path,
)
from app.sandbox.secret_files import SECRET_PATHSPECS
from app.sandbox.templates import TEMPLATES

log = get_logger(__name__)

# One worktree creation at a time per session in this process: a turn and a panel request (RPC) can both open the
# session's sandbox at once. Across processes, create_worktree() re-checks after a failed `git worktree add`.
_WORKTREE_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
WORKTREE_WAIT_S = 10.0


async def snapshot_verify(
    manager: SandboxManager, c: Container, root: str, *, own_yaml: bool = True
) -> tuple[VerifyConfig, int]:
    """The check commands detected from the files under `root` (plan 5.10), and how many files there are.

    `own_yaml=False`: an .agent/agent.yaml the project did not have at import was written in a session, so it adds
    to the checks the files give instead of replacing them (ADR 0050)."""
    snap = await manager.fileops(c, {"op": "snapshot", "root": root})
    if not snap.get("ok"):
        raise SandboxError(str(snap.get("error", "snapshot_failed")), str(snap.get("message", "")))
    repo = RepoSnapshot(
        root_files=set(snap.get("root_files") or []),
        has_tests_dir=bool(snap.get("has_tests_dir")),
        has_test_files=bool(snap.get("has_test_files")),
        has_py_tests=None if snap.get("has_py_tests") is None else bool(snap["has_py_tests"]),
        package_json=snap.get("package_json"),
        pyproject=snap.get("pyproject"),
        agent_yaml=snap.get("agent_yaml"),
    )
    cfg = detect(repo)
    if not own_yaml and repo.agent_yaml:
        cfg = grow(detect(dataclasses.replace(repo, agent_yaml=None)), cfg)
    return cfg, int(snap.get("file_count") or 0)


async def worktree_verify(
    manager: SandboxManager,
    c: Container,
    root: str,
    base: VerifyConfig,
    override: dict[str, Any] | None,
    *,
    own_yaml: bool = True,
) -> VerifyConfig:
    """A session's checks as its worktree is now: `base` (the checks so far) plus what detection finds in its files,
    with the project's settings on top.

    Detection at import alone left a project that started empty without checks for good, and missed a
    requirements file or a package.json that a session added (ADR 0050). The checks only grow (`grow`)."""
    detected, _ = await snapshot_verify(manager, c, root, own_yaml=own_yaml)
    return merge_settings(grow(base, detected), override)


def _worktree_lock(session_id: str) -> asyncio.Lock:
    lock = _WORKTREE_LOCKS.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _WORKTREE_LOCKS[session_id] = lock
    return lock


IMPORT_DIR = "/workspace/.import"
CLONE_TIMEOUT_S = 900
PUSH_TIMEOUT_S = 300
MAX_DIFF_BYTES = 1024 * 1024

ChangeStatus = Literal["added", "modified", "deleted"]


@dataclass
class ImportResult:
    default_branch: str
    head: str
    verify: VerifyConfig
    file_count: int


@dataclass
class WorktreeInfo:
    path: str
    branch: str
    base_commit: str


@dataclass
class FileChange:
    path: str
    status: ChangeStatus
    additions: int
    deletions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "status": self.status,
            "additions": self.additions,
            "deletions": self.deletions,
        }


class MergeConflict(SandboxError):
    def __init__(self, files: list[str]) -> None:
        super().__init__("merge_conflict", "The merge has conflicts; nothing was changed")
        self.files = files


def branch_name(session_id: str) -> str:
    return f"agent/{short_id(session_id)}"


def q(value: str) -> str:
    return shlex.quote(value)


def checkpoint_ref(session_id: str) -> str:
    """The ref that records the session's last checkpoint (or undo target), so checkpoint() can tell whether the
    agent committed work itself since then."""
    return f"refs/ca/checkpoints/{session_id}"


_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

# Push (ADR 0020) from a new bare repository in the push container's own /tmp, which borrows the project's objects
# (alternates) and has no hooks or config of the project's: the agent can change /workspace/repo/.git (hooks, url
# rewrites, credential helpers, includes), and none of that may run or apply while git holds the token.
# Arguments: $1 remote URL, $2 commit, $3 branch, $4 object format, $5 the project's git directory.
_PUSH_SCRIPT = (
    "set -e; tmp=$(mktemp -d /tmp/ca-push.XXXXXX); "
    'git init -q --bare --object-format="$4" "$tmp"; '
    'printf "%s\\n" "$5/objects" > "$tmp/objects/info/alternates"; '
    'if [ -f "$5/shallow" ]; then cp "$5/shallow" "$tmp/shallow"; fi; '
    'exec git -C "$tmp" -c core.hooksPath=/dev/null -c credential.helper= '
    'push --porcelain --no-verify -- "$1" "$2:refs/heads/$3"'
)


class Workspace:
    """Git and file operations for one project volume."""

    def __init__(self, manager: SandboxManager, project_id: str) -> None:
        self.m = manager
        self.project_id = project_id
        self.volume = volume_name(project_id)
        self._maintenance: set[str] = set()  # names of the maintenance containers this object started

    # ------------------------------------------------------------------ helpers
    async def _import_container(self, network: str | None = None) -> Container:
        """A new short-lived maintenance container for one operation (import, push, session cleanup).

        Each operation gets its own: a shared one was reused whatever network the next operation asked for, and
        removed by whichever operation finished first (a push during a session cleanup broke both)."""
        await self.m.ensure_volume(self.project_id)
        name = import_container_name(self.project_id, short_id(new_id()))
        self._maintenance.add(name)
        return await self.m.ensure_container(
            name,
            volume=self.volume,
            workdir=WORKSPACE,
            labels={LABEL_PROJECT: self.project_id, LABEL_KIND: "import"},
            network=network,
        )

    async def _git(
        self, c: Container, args: str, *, cwd: str = REPO, check: bool = True, timeout_s: float = 120
    ) -> str:
        res = await self.m.sh(c, f"git {args}", workdir=cwd, check=check, timeout_s=timeout_s)
        return res.stdout.strip()

    async def _snapshot_verify(self, c: Container, root: str = REPO) -> tuple[VerifyConfig, int]:
        return await snapshot_verify(self.m, c, root)

    async def _finish_import(self, c: Container) -> ImportResult:
        branch = await self._git(c, "symbolic-ref --short HEAD", check=False) or "main"
        head = await self._git(c, "rev-parse HEAD")
        cfg, count = await self._snapshot_verify(c)
        return ImportResult(default_branch=branch, head=head, verify=cfg, file_count=count)

    async def _reset_repo_dir(self, c: Container) -> None:
        await self.m.sh(c, f"rm -rf {REPO} {IMPORT_DIR} && mkdir -p {IMPORT_DIR}", workdir=WORKSPACE)

    async def close_import_container(self, c: Container | None = None) -> None:
        """Remove a maintenance container; without one, every one this object started."""
        for name in [c.name] if c is not None else sorted(self._maintenance):
            await self.m.remove_container(name)
            self._maintenance.discard(name)

    # ------------------------------------------------------------------ imports
    async def import_git(self, url: str, token: str | None = None, branch: str | None = None) -> ImportResult:
        """Clone over https. A token is handed to git once through GIT_ASKPASS, never stored or logged."""
        c = await self._import_container(network="bridge")
        try:
            await self._reset_repo_dir(c)
            env = {"GIT_TERMINAL_PROMPT": "0"}
            if token:
                env |= {"GIT_ASKPASS": "/opt/agent-tools/askpass.sh", "CA_GIT_TOKEN": token}
            branch_arg = f"--branch {q(branch)} " if branch else ""
            res = await self.m.exec(
                c,
                ["bash", "-c", f"git clone --no-tags {branch_arg}-- {q(url)} {REPO} 2>&1"],
                workdir=WORKSPACE,
                env=env,
                timeout_s=CLONE_TIMEOUT_S,
            )
            if res.exit_code != 0:
                msg = redact_text(res.stdout.strip()[-1500:])
                if token:
                    msg = msg.replace(token, "***")
                lowered = msg.lower()
                if "could not read username" in lowered or "authentication failed" in lowered:
                    msg = (
                        "The repository was not found, or it is private and needs an access token. "
                        "Check the URL, or add a token with read access."
                    )
                elif "could not resolve host" in lowered:
                    msg = "The git host could not be reached. Check the URL and the network."
                raise SandboxError("clone_failed", msg or "git clone failed")
            return await self._finish_import(c)
        finally:
            await self.close_import_container(c)

    async def import_zip(self, host_zip_path: str) -> ImportResult:
        """Copy the uploaded zip into the volume, unpack it safely inside the sandbox, then commit it."""
        c = await self._import_container(network="none")
        try:
            await self._reset_repo_dir(c)
            await self.m.put_file_streamed(c, IMPORT_DIR, "upload.zip", host_zip_path)
            res = await self.m.exec(
                c,
                ["python3", "/opt/agent-tools/safeunzip.py", f"{IMPORT_DIR}/upload.zip", REPO],
                workdir=WORKSPACE,
                timeout_s=600,
            )
            if res.exit_code != 0:
                try:
                    msg = str(json.loads(res.stdout).get("message"))
                except (ValueError, AttributeError):
                    msg = (res.stderr or res.stdout)[-1000:]
                raise SandboxError("unzip_failed", msg or "Could not unpack the zip")
            await self._init_and_commit(c, "Initial import from zip")
            await self.m.sh(c, f"rm -rf {IMPORT_DIR}", workdir=WORKSPACE, check=False)
            return await self._finish_import(c)
        finally:
            await self.close_import_container(c)

    async def import_template(self, template: str = "blank") -> ImportResult:
        files = TEMPLATES.get(template) or TEMPLATES["blank"]
        c = await self._import_container(network="none")
        try:
            await self._reset_repo_dir(c)
            await self.m.sh(c, f"mkdir -p {REPO}", workdir=WORKSPACE)
            await self.m.put_files(c, REPO, {k: v.encode("utf-8") for k, v in files.items()})
            await self._init_and_commit(c, f"Start from the {template} template")
            return await self._finish_import(c)
        finally:
            await self.close_import_container(c)

    async def _init_and_commit(self, c: Container, message: str) -> None:
        await self.m.sh(
            c,
            f"git init -q -b main . && git add -A && git commit -q --allow-empty -m {q(message)}",
            workdir=REPO,
        )

    # ------------------------------------------------------------------ worktrees
    async def create_worktree(
        self, c: Container, session_id: str, base_ref: str | None = None
    ) -> WorktreeInfo:
        """`git worktree add` for the session, on a new branch agent/<short_id> from the default branch.

        Safe to call at the same time from several places (a turn and a panel request): the first one creates the
        worktree, the others wait and return it.
        """
        async with _worktree_lock(session_id):
            existing = await self._existing_worktree(c, session_id)
            if existing is not None:
                return existing
            path = worktree_path(session_id)
            branch = branch_name(session_id)
            ref = base_ref or "HEAD"
            await self.m.sh(c, "mkdir -p /workspace/.worktrees", workdir=WORKSPACE)
            try:
                await self._git(c, f"worktree add -q -b {q(branch)} {q(path)} {q(ref)}")
            except SandboxError:
                # Another process may be creating the same worktree: wait for it instead of failing.
                loop = asyncio.get_running_loop()
                deadline = loop.time() + WORKTREE_WAIT_S
                while loop.time() < deadline:
                    await asyncio.sleep(0.25)
                    existing = await self._existing_worktree(c, session_id)
                    if existing is not None:
                        return existing
                raise
            base = await self._git(c, "rev-parse HEAD", cwd=path)
            return WorktreeInfo(path=path, branch=branch, base_commit=base)

    async def _existing_worktree(self, c: Container, session_id: str) -> WorktreeInfo | None:
        path = worktree_path(session_id)
        branch = branch_name(session_id)
        found = await self.m.sh(
            c, f"test -d {q(path)}/.git || test -f {q(path)}/.git", workdir=WORKSPACE, check=False
        )
        if found.exit_code != 0:
            return None
        base = await self._git(c, f"merge-base {q(branch)} HEAD", cwd=REPO, check=False)
        if not base:
            base = await self._git(c, "rev-parse HEAD", cwd=path, check=False)
        if not base:
            return None  # created but not checked out yet
        return WorktreeInfo(path=path, branch=branch, base_commit=base)

    async def remove_worktree(self, c: Container, session_id: str) -> None:
        path = worktree_path(session_id)
        await self._git(c, f"worktree remove --force {q(path)}", check=False)
        await self._git(c, f"branch -D {q(branch_name(session_id))}", check=False)
        await self._git(c, f"update-ref -d {q(checkpoint_ref(session_id))}", check=False)
        await self.m.sh(c, f"rm -rf {q(path)}; git -C {REPO} worktree prune", workdir=WORKSPACE, check=False)

    async def drop_session(self, session_id: str) -> None:
        """Remove a deleted session's worktree and branch, from a short-lived maintenance container."""
        c = await self._import_container(network="none")
        try:
            await self.m.end_session(c, session_id)
            await self.remove_worktree(c, session_id)
        finally:
            await self.close_import_container(c)

    # ------------------------------------------------------------------ checkpoints
    async def checkpoint(self, c: Container, session_id: str, message: str) -> str | None:
        """Commit everything in the worktree. Returns the checkpoint commit, or None when nothing changed.

        When the agent committed its work itself (`git commit` in bash), the tree is clean but HEAD moved since the
        last checkpoint: HEAD is then the checkpoint. Returning None there made Undo reset past the task before.
        """
        path = worktree_path(session_id)
        ref = checkpoint_ref(session_id)
        await self._git(c, "add -A", cwd=path)
        status = await self._git(c, "status --porcelain", cwd=path)
        if status:
            await self._git(c, f"commit -q -m {q(message)}", cwd=path)
        head = await self._git(c, "rev-parse HEAD", cwd=path)
        if not status:
            last = await self.last_checkpoint(c, session_id)
            if last is None:  # no checkpoint yet: the session base (its fork point from the default branch)
                last = await self._git(c, f"merge-base {q(head)} HEAD", check=False) or None
            if last is None or last == head:
                return None
        await self._git(c, f"update-ref {q(ref)} {q(head)}", cwd=path)
        return head

    async def last_checkpoint(self, c: Container, session_id: str) -> str | None:
        """The commit of the session's last checkpoint or undo, when one was recorded."""
        ref = checkpoint_ref(session_id)
        out = await self._git(c, f"rev-parse -q --verify {q(ref + '^{commit}')}", check=False)
        return out or None

    async def pending_diff(self, c: Container, session_id: str, base: str = "HEAD") -> str:
        """The diff of the work since the last checkpoint (uncommitted and new files), for review and handoffs; with
        `base` (the session's base commit, for `/review`), every change of the session.

        Secret files are left out in every folder (the same pathspecs as the git_diff tool)."""
        path = worktree_path(session_id)
        specs = " ".join(q(s) for s in SECRET_PATHSPECS)
        res = await self.m.sh(
            c,
            "git add -A -N . >/dev/null 2>&1; "
            f"git diff {q(base)} --no-color --no-renames -- . {specs}; "
            "git reset -q >/dev/null 2>&1; true",
            workdir=path,
            check=False,
            timeout_s=60,
        )
        return res.stdout

    async def list_files(self, c: Container, session_id: str, limit: int = 5000) -> tuple[list[str], bool]:
        """Tracked and untracked (not ignored) files of the worktree, for the @ file picker."""
        out = await self._git(
            c, "ls-files --cached --others --exclude-standard", cwd=worktree_path(session_id)
        )
        files = sorted({line for line in out.splitlines() if line})
        return files[:limit], len(files) > limit

    async def head(self, c: Container, session_id: str) -> str:
        return await self._git(c, "rev-parse HEAD", cwd=worktree_path(session_id))

    async def undo(self, c: Container, session_id: str, to_commit: str) -> None:
        """Reset the session branch to a previous checkpoint (the branch belongs to the session)."""
        path = worktree_path(session_id)
        await self._git(c, f"reset -q --hard {q(to_commit)}", cwd=path)
        await self._git(c, "clean -fdq", cwd=path)
        await self._git(c, f"update-ref {q(checkpoint_ref(session_id))} HEAD", cwd=path)

    async def revert_file(self, c: Container, session_id: str, base_commit: str, rel_path: str) -> None:
        """Restore one file to its state at the session base (delete it if it did not exist then)."""
        path = worktree_path(session_id)
        rel = _safe_rel(rel_path)
        exists = await self.m.sh(
            c, f"git cat-file -e {q(base_commit + ':' + rel)}", workdir=path, check=False
        )
        if exists.exit_code == 0:
            await self._git(c, f"checkout {q(base_commit)} -- {q(rel)}", cwd=path)
        else:
            await self._git(c, f"rm -q -f --cached --ignore-unmatch -- {q(rel)}", cwd=path, check=False)
            await self.m.sh(c, f"rm -f -- {q(rel)}", workdir=path)

    async def changes(self, c: Container, session_id: str, base_commit: str) -> list[FileChange]:
        """Changed files vs the session base, including uncommitted and untracked files."""
        path = worktree_path(session_id)
        numstat = await self._git(c, f"diff --numstat --no-renames {q(base_commit)} --", cwd=path)
        names = await self._git(c, f"diff --name-status --no-renames {q(base_commit)} --", cwd=path)
        untracked = await self.m.sh(
            c,
            "git ls-files --others --exclude-standard -z | head -z -n 2000 | "
            'while IFS= read -r -d \'\' f; do printf \'%s\t%s\n\' "$(wc -l < "$f")" "$f"; done',
            workdir=path,
            check=False,
        )
        stats: dict[str, tuple[int, int]] = {}
        for line in numstat.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                adds = int(parts[0]) if parts[0].isdigit() else 0
                dels = int(parts[1]) if parts[1].isdigit() else 0
                stats[parts[-1]] = (adds, dels)
        result: list[FileChange] = []
        for line in names.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            code = parts[0][:1]
            p = parts[-1]
            status: ChangeStatus = "added" if code == "A" else "deleted" if code == "D" else "modified"
            adds, dels = stats.get(p, (0, 0))
            result.append(FileChange(p, status, adds, dels))
        seen = {f.path for f in result}
        for line in untracked.stdout.splitlines():
            raw_count, _, p = line.partition("\t")
            count = raw_count.strip()
            if p and p not in seen and count.isdigit():
                result.append(FileChange(p, "added", int(count), 0))
        return sorted(result, key=lambda f: f.path)

    async def file_versions(
        self, c: Container, session_id: str, base_commit: str, rel_path: str
    ) -> dict[str, Any]:
        """Original (at base) and modified (worktree) text of one file, max 1 MB each."""
        path = worktree_path(session_id)
        rel = _safe_rel(rel_path)
        orig = await self.m.sh(
            c, f"git cat-file -s {q(base_commit + ':' + rel)} 2>/dev/null", workdir=path, check=False
        )
        original: str | None = None
        too_large = False
        if orig.exit_code == 0:
            if int(orig.stdout.strip() or 0) > MAX_DIFF_BYTES:
                too_large = True
            else:
                original = (await self._git(c, f"show {q(base_commit + ':' + rel)}", cwd=path)) + "\n"
        modified = await self.m.fileops(
            c, {"op": "read_raw", "root": path, "path": rel, "allow_secrets": True}
        )
        mod_text: str | None = None
        if modified.get("ok"):
            if modified.get("too_large") or modified.get("binary"):
                too_large = too_large or bool(modified.get("too_large"))
            else:
                mod_text = modified.get("content")
        return {
            "path": rel,
            "original": original,
            "modified": mod_text,
            "too_large": too_large,
            "language": _language(rel),
        }

    # ------------------------------------------------------------------ merge
    async def merge(
        self, c: Container, session_id: str, default_branch: str, message: str | None = None
    ) -> str:
        """Merge agent/<short> into the default branch in /workspace/repo. A conflict aborts and raises."""
        branch = branch_name(session_id)
        await self._git(c, f"checkout -q {q(default_branch)}")
        res = await self.m.sh(
            c,
            f"git merge --no-ff -m {q(message or f'Merge {branch}')} {q(branch)}",
            workdir=REPO,
            check=False,
        )
        if res.exit_code != 0:
            conflicted = await self._git(c, "diff --name-only --diff-filter=U", check=False)
            await self._git(c, "merge --abort", check=False)
            files = [f for f in conflicted.splitlines() if f]
            if files:
                raise MergeConflict(files)
            raise SandboxError("merge_failed", (res.stderr or res.stdout).strip()[-1000:])
        return await self._git(c, "rev-parse HEAD")

    # ------------------------------------------------------------------ push (ADR 0020)
    async def push_branch(
        self, session_c: Container, session_id: str, url: str, branch: str, token: str | None = None
    ) -> str:
        """Push the session's HEAD to `url` as `branch` from a short-lived container that has network access.

        No force push: a branch that already has other commits is refused. The token reaches git once through
        GIT_ASKPASS, as for a clone; it is never stored, written to git config or logged. The commit is read in the
        session's own container (`session_c`); in the push container no git command runs in the project's repository,
        whose hooks and config the agent can change (see _PUSH_SCRIPT). Returns the pushed commit.
        """
        commit = await self.head(session_c, session_id)
        if not _COMMIT.fullmatch(commit):
            raise SandboxError("push_failed", "The session has no commit to push")
        c = await self._import_container(network="bridge")
        try:
            env = {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": "/dev/null"}
            if token:
                env |= {"GIT_ASKPASS": "/opt/agent-tools/askpass.sh", "CA_GIT_TOKEN": token}
            object_format = "sha256" if len(commit) == 64 else "sha1"
            res = await self.m.exec(
                c,
                ["bash", "-c", _PUSH_SCRIPT, "ca-push", url, commit, branch, object_format, f"{REPO}/.git"],
                workdir=WORKSPACE,
                env=env,
                timeout_s=PUSH_TIMEOUT_S,
                secret=True,
            )
            if res.exit_code != 0:
                raw = redact_text(f"{res.stdout}\n{res.stderr}".strip()[-1500:])
                if token:
                    raw = raw.replace(token, "***")
                raise SandboxError("push_failed", push_error_message(raw, has_token=bool(token)))
            return commit
        finally:
            await self.close_import_container(c)


def push_error_message(output: str, *, has_token: bool) -> str:
    """A short, actionable message for a failed `git push` (the raw output is already redacted)."""
    low = output.lower()
    if "could not resolve host" in low or ("unable to access" in low and "resolve" in low):
        return "The git host could not be reached. Check the URL and the network."
    if any(s in low for s in ("non-fast-forward", "fetch first", "[rejected]", "! [remote rejected]")):
        if "protected branch" in low or ("protected" in low and "branch" in low):
            return "The branch is protected on the remote. Push to another branch and open a pull request."
        return "That branch already exists on the remote with other commits. Choose another branch name."
    if any(
        s in low for s in ("could not read username", "authentication failed", "invalid username or password")
    ):
        return (
            "The remote asked for a login. Add an access token with write access to the repository."
            if not has_token
            else "The token was refused. Check that it is valid and has write access (Contents: read and write)."
        )
    if ("permission to" in low and "denied" in low) or "403" in low or "write access" in low:
        return "The token cannot write to this repository. Give it write access (Contents: read and write)."
    if "repository not found" in low or "not found" in low:
        return "The repository was not found, or the token cannot see it. Check the URL and the token."
    tail = output.strip().splitlines()[-1] if output.strip() else ""
    return f"git push failed: {tail[:300]}" if tail else "git push failed"


def _safe_rel(rel_path: str) -> str:
    rel = posixpath.normpath(rel_path.replace("\\", "/")).lstrip("/")
    if rel.startswith("..") or rel in {"", "."} or rel.split("/", 1)[0] == ".git":
        raise SandboxError("path_outside", f"Path is outside the project: {rel_path}")
    return rel


_LANGS = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".json": "json",
    ".md": "markdown",
    ".css": "css",
    ".scss": "scss",
    ".html": "html",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".sh": "shell",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".sql": "sql",
    ".txt": "plaintext",
}


def _language(path: str) -> str:
    return _LANGS.get(posixpath.splitext(path)[1].lower(), "plaintext")
