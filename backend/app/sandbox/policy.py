"""Command policy (plan section 12). Best effort: the sandbox is the real boundary.

classify(command, worktree) -> Decision(action="allow" | "ask" | "deny", reason)
- deny: sudo, docker, mount, fork bombs, publishing packages, writes to /etc or /usr
- ask:  git push, git remote set-url, curl/wget piped to a shell, rm -rf on paths outside the worktree
"""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass
from typing import Literal

Action = Literal["allow", "ask", "deny"]


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str = ""


ALLOW = Decision("allow")

_SEGMENT_SPLIT = re.compile(r"\|\||&&|;|\||&|\n|\$\(|`|\(|\)")
_FORK_BOMB = re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")
_SHELL = r"(?:ba|z|da|k)?sh\b"
_PIPE_TO_SHELL = re.compile(
    # curl ... | sh, | /bin/bash, | sudo bash, | env bash (also after another pipe: curl ... | tee x | sh)
    rf"\b(?:curl|wget)\b[^\n;&]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:env\s+)?(?:\S*/)?{_SHELL}"
    # sh -c "$(curl ...)", eval "$(curl ...)", source "$(curl ...)"
    rf"|\b(?:{_SHELL}|eval|source)\s+(?:-c\s+)?[\"']?\$\(\s*(?:curl|wget)\b"
    # bash <(curl ...), source <(curl ...), . <(curl ...)
    rf"|(?:\b{_SHELL}|\bsource|(?:^|\s)\.)\s+<\(\s*(?:curl|wget)\b"
)
_WRITE_REDIRECT = re.compile(r"(?:>>?|\btee\s+(?:-a\s+)?)\s*[\"']?(/(?:etc|usr)(?:/|\b)[^\s\"']*)")
_SYSTEM_PREFIXES = ("/etc", "/usr")
# Shell words that can start a segment before the command itself: `if x; then git push; fi`, `do sudo ...; done`
_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{"}


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def _strip_env_and_wrappers(tokens: list[str]) -> list[str]:
    """Drop leading VAR=value assignments, shell keywords (if, then, do, ...) and harmless wrappers (env, nohup,
    time, nice, timeout N)."""
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            i += 1
            continue
        if t in _KEYWORDS or t in {"env", "nohup", "time", "nice", "command", "exec", "xargs"}:
            i += 1
            continue
        if t == "timeout":
            i += 2 if i + 1 < len(tokens) else 1
            continue
        break
    return tokens[i:]


def _is_system_path(path: str) -> bool:
    norm = posixpath.normpath(path)
    return any(norm == p or norm.startswith(p + "/") for p in _SYSTEM_PREFIXES)


def _outside_worktree(path: str, worktree: str, cwd: str | None) -> bool:
    """Whether `path`, relative to `cwd` (the folder the command runs in), is outside the worktree. `cwd` is None
    after a `cd` the policy cannot follow: a relative path then counts as outside."""
    if path.startswith("~") or path.startswith("$HOME"):
        return True
    base = posixpath.normpath(worktree)
    if not path.startswith("/"):
        if cwd is None:
            return True
        path = posixpath.join(cwd, path)
    full = posixpath.normpath(path)
    if "*" in path and full.rstrip("/*") == base:
        return False
    return not (full == base or full.startswith(base + "/")) or full == "/"


def _after_cd(tokens: list[str], cwd: str | None) -> str | None:
    """The folder the shell is in after this segment: changed by `cd` and `pushd`; None when the policy cannot tell
    (`cd` alone, `cd -`, `cd ~`, `cd "$X"`, `popd`)."""
    toks = _strip_env_and_wrappers(tokens)
    if not toks or toks[0] not in {"cd", "pushd", "popd"}:
        return cwd
    args = [a for a in toks[1:] if a == "-" or not a.startswith("-")]
    if toks[0] == "popd" or not args or args[0] == "-" or args[0].startswith(("~", "$", "+")):
        return None
    if args[0].startswith("/"):
        return posixpath.normpath(args[0])
    return posixpath.normpath(posixpath.join(cwd, args[0])) if cwd is not None else None


_GIT_OPTS_WITH_VALUE = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}


def _git_subcommand(args: list[str]) -> list[str]:
    """git's global options come before the subcommand; some of them take a separate value."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in _GIT_OPTS_WITH_VALUE:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        break
    return [a for a in args[i:] if not a.startswith("-")]


def _check_segment(tokens: list[str], worktree: str, cwd: str | None) -> Decision:
    toks = _strip_env_and_wrappers(tokens)
    if not toks:
        return ALLOW
    prog = posixpath.basename(toks[0])
    args = toks[1:]

    if prog in {"sudo", "su", "doas"}:
        return Decision("deny", f"`{prog}` is not allowed in the sandbox")
    if prog in {"docker", "podman", "nerdctl", "kubectl"}:
        return Decision("deny", f"`{prog}` is not available to the agent")
    if prog in {
        "mount",
        "umount",
        "chroot",
        "nsenter",
        "unshare",
        "insmod",
        "modprobe",
        "reboot",
        "shutdown",
    }:
        return Decision("deny", f"`{prog}` is not allowed in the sandbox")
    if prog in {"npm", "pnpm", "yarn"} and args[:1] == ["publish"]:
        return Decision("deny", "Publishing packages is not allowed")
    if prog == "twine" and args[:1] == ["upload"]:
        return Decision("deny", "Publishing packages is not allowed")
    if prog in {"pip", "pip3"} and args[:1] == ["upload"]:
        return Decision("deny", "Publishing packages is not allowed")
    if prog in {"python", "python3"} and args[:3] == ["-m", "twine", "upload"]:
        return Decision("deny", "Publishing packages is not allowed")
    if prog in {"cargo", "gem"} and args[:1] in (["publish"], ["push"]):
        return Decision("deny", "Publishing packages is not allowed")
    if prog in {"cp", "mv", "install", "ln", "rm", "chmod", "chown", "touch", "mkdir", "tee", "dd", "sed"}:
        targets = [a for a in args if not a.startswith("-")]
        if prog == "dd":
            targets = [a.split("=", 1)[1] for a in args if a.startswith("of=")]
        if prog == "sed" and not any(a.startswith("-i") for a in args):
            targets = []
        if cwd is not None:  # after `cd /etc`, a relative target is in /etc
            targets = [posixpath.join(cwd, t) for t in targets]
        if any(_is_system_path(t) for t in targets):
            return Decision("deny", "Writing to /etc or /usr is not allowed")

    if prog == "git" and args:
        sub = _git_subcommand(args)
        if sub[:1] == ["push"]:
            return Decision("ask", "The agent wants to push to a git remote")
        if sub[:2] == ["remote", "set-url"] or sub[:2] == ["remote", "add"]:
            return Decision("ask", "The agent wants to change a git remote")
    if prog == "rm":
        flags = "".join(a for a in args if a.startswith("-") and not a.startswith("--"))
        recursive = "r" in flags.lower() or "--recursive" in args
        force = "f" in flags or "--force" in args
        if recursive and force:
            paths = [a for a in args if not a.startswith("-")]
            if any(_outside_worktree(p, worktree, cwd) for p in paths):
                return Decision("ask", "The agent wants to delete files outside the project folder")
    return ALLOW


def classify(command: str, worktree: str = "/workspace") -> Decision:
    text = command.strip()
    if not text:
        return Decision("deny", "Empty command")
    if _FORK_BOMB.search(text.replace(" ", "")) or _FORK_BOMB.search(text):
        return Decision("deny", "Fork bombs are not allowed")
    redirect = _WRITE_REDIRECT.search(text)
    if redirect:
        return Decision("deny", "Writing to /etc or /usr is not allowed")

    worst = ALLOW
    # Follows `cd`, so that `cd .. && rm -rf x` is judged in the folder it runs in.
    cwd: str | None = posixpath.normpath(worktree)
    for segment in _SEGMENT_SPLIT.split(text):
        if not segment.strip():
            continue
        tokens = _tokens(segment)
        d = _check_segment(tokens, worktree, cwd)
        if d.action == "deny":
            return d
        if d.action == "ask" and worst.action == "allow":
            worst = d
        cwd = _after_cd(tokens, cwd)
    if _PIPE_TO_SHELL.search(text) and worst.action == "allow":
        worst = Decision("ask", "The agent wants to run a script downloaded from the internet")
    return worst
