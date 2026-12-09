"""Environment problems in a failed check (ADR 0012).

A stronger model cannot fix a sandbox without network or memory, so these failures must not escalate. Rules only, no
model call. Two kinds:

- `fixable`: the agent can fix it in the sandbox (a missing package or test tool): one guided retry on the same model.
- `user`: only the user can fix it (network, disk, memory, a missing system tool): stop and say what is wrong.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

EnvKind = Literal["network", "resources", "missing_tool", "missing_dependency"]

# Only signs of a missing network: an application error that merely mentions a URL is not enough.
_NETWORK = re.compile(
    r"Could not resolve host|Temporary failure in name resolution|Name or service not known|"
    r"Network is unreachable|getaddrinfo (?:ENOTFOUND|EAI_AGAIN)|"
    r"npm ERR! (?:network|code E(?:TIMEDOUT|CONNRESET|AI_AGAIN|NOTFOUND))|"
    r"(?:ReadTimeoutError|ConnectTimeoutError|NewConnectionError|NameResolutionError)[^\n]*"
    r"(?:pypi\.org|pythonhosted\.org|registry\.npmjs\.org|registry\.yarnpkg\.com)|"
    r"Could not fetch URL https://pypi\.org",
    re.I,
)
# Disk and process limits only. A timeout or an out-of-memory crash is usually the code's own fault (an endless loop or
# recursion), so it stays a code failure.
_RESOURCES = re.compile(
    r"No space left on device|Cannot allocate memory|fork: retry: Resource temporarily unavailable", re.I
)
# Shell messages for a missing program: "bash: line 1: foo: command not found", "sh: 1: foo: not found".
_NOT_FOUND = re.compile(
    r"(?:^|[\s:])([\w.+-]+): command not found|^(?:/bin/)?sh: \d+: ([\w.+-]+): not found", re.M
)
_PY_MODULE = re.compile(r"ModuleNotFoundError: No module named ['\"]([\w.]+)['\"]")
_JS_MODULE = re.compile(r"Cannot find (?:module|package) ['\"]([^'\"]+)['\"]")

# Tools a project installs with its own dependencies: the agent can add them (pip/npm), so they are fixable.
PROJECT_TOOLS = frozenset(
    {
        "pytest",
        "ruff",
        "mypy",
        "black",
        "flake8",
        "pylint",
        "coverage",
        "tox",
        "uv",
        "poetry",
        "tsc",
        "eslint",
        "prettier",
        "jest",
        "vitest",
        "mocha",
        "next",
        "vite",
        "ts-node",
        "tsx",
    }
)


@dataclass(frozen=True)
class EnvIssue:
    kind: EnvKind
    detail: str

    @property
    def fixable(self) -> bool:
        return self.kind in {"missing_dependency"}

    def describe(self) -> str:
        return {
            "network": "the sandbox could not reach the network",
            "resources": "the sandbox ran out of disk space or memory",
            "missing_tool": "a program the checks need is not installed in the sandbox",
            "missing_dependency": "a package the code needs is not installed",
        }[self.kind] + (f" ({self.detail})" if self.detail else "")


def classify(stage: str, output: str) -> EnvIssue | None:
    """The environment problem behind a failed stage, or None when it looks like a problem in the code."""
    text = output or ""
    m = _NETWORK.search(text)
    if m:
        return EnvIssue("network", m.group(0)[:120])
    m = _RESOURCES.search(text)
    if m:
        return EnvIssue("resources", m.group(0)[:120])
    m = _NOT_FOUND.search(text)
    if m:
        tool = m.group(1) or m.group(2)
        if tool in PROJECT_TOOLS:
            return EnvIssue("missing_dependency", f"{tool} is not installed")
        return EnvIssue("missing_tool", f"{tool} is not installed")
    if stage in {"setup", "build", "test", "acceptance", "typecheck", "lint"}:
        m = _PY_MODULE.search(text) or _JS_MODULE.search(text)
        if m:
            name = m.group(1)
            if not name.startswith((".", "/")):
                return EnvIssue("missing_dependency", f"module {name}")
    return None


def fix_message(issue: EnvIssue) -> str:
    """The guided retry for a fixable environment problem (sent instead of the plain check output)."""
    return (
        f"This failure looks like an environment problem: {issue.describe()}. If it is a third-party package, add it "
        "to the project's dependency file (requirements, pyproject.toml or package.json), install it, and run the "
        "checks again. If it is a module of this project, fix the import or the file name instead. Do not change "
        "unrelated code, and do not remove or skip tests. Then call finish()."
    )
