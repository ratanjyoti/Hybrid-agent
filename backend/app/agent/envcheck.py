"""Environment problems in a failed check (ADR 0012).

A stronger model cannot fix a sandbox without network or memory, so these failures must not escalate. Rules only, no
model call. Two kinds:

- `fixable`: the agent can fix it in the sandbox (a missing package or test tool, or a package pip cannot build for
  this Python): one guided retry on the same model.
- `user`: only the user can fix it (network, disk, memory, a missing system tool): stop and say what is wrong.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

EnvKind = Literal["network", "resources", "missing_tool", "missing_dependency", "package_build"]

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
# pip could not build a package from source: no wheel for this Python version or platform, and the build needs system
# libraries the sandbox does not have (ADR 0050). Its output also holds "sh: 1: sdl2-config: not found" lines: the
# missing program is not the problem, the package choice is.
_PKG_NAMED = re.compile(
    # pip 25: "Failed to build 'pygame' when getting requirements to build wheel"; not "... to build editable", the
    # project's own `pip install -e .`, whose failure is the code's.
    r"Failed to build '([\w.-]+)'(?![^\n]*editable)|"
    r"Failed building wheel for ([\w.-]+)|"
    r"Could not build wheels for ([\w.-]+)",
    re.I,
)
_PKG_BUILD = re.compile(
    r"Failed to build installable wheels|metadata-generation-failed|"
    r"(?:Getting requirements to build wheel|Preparing metadata \(pyproject\.toml\)) did not run successfully",
    re.I,
)
# The project's own editable build failed (`pip install -e .`): its build configuration is the code's to fix.
_OWN_BUILD = re.compile(
    r"(?:to build editable|editable metadata \(pyproject\.toml\)) did not run successfully|"
    r"Failed building editable for|Failed to build '[\w.-]+' when [^\n]*editable",
    re.I,
)
# A lock file that no longer matches package.json: the agent changed the dependencies by hand. `npm install` (or the
# package manager's add command) updates it.
_LOCK_STALE = re.compile(
    r"can only install packages when your package\.json and package-lock\.json[^\n]*in sync|"
    r"Your lockfile needs to be updated, but yarn was run with `--frozen-lockfile`|"
    r"ERR_PNPM_OUTDATED_LOCKFILE",
    re.I,
)
_OWN_NAME = re.compile(
    r"Failed building editable for ([\w.-]+)", re.I
)  # pip <= 24 also says "Could not build wheels"
# "╰─> pygame" under "Failed to build installable wheels"
_PKG_ARROW = re.compile(r"^\s*╰─>\s*([\w.-]+)\s*$", re.M)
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
        return self.kind in {"missing_dependency", "package_build"}

    def describe(self) -> str:
        return {
            "network": "the sandbox could not reach the network",
            "resources": "the sandbox ran out of disk space or memory",
            "missing_tool": "a program the checks need is not installed in the sandbox",
            "missing_dependency": "a package the code needs is not installed",
            "package_build": "pip could not build a package for this Python version",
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
    own = {n.lower() for n in _OWN_NAME.findall(text)}
    for m in _PKG_NAMED.finditer(text):
        name = next((g for g in m.groups() if g), "")
        if name.lower() not in own:
            return EnvIssue("package_build", name)
    if _PKG_BUILD.search(text) and not _OWN_BUILD.search(text):
        arrow = _PKG_ARROW.search(text)
        return EnvIssue("package_build", arrow.group(1) if arrow else "")
    m = _LOCK_STALE.search(text)
    if m:
        found = m.group(0).lower()
        command = "pnpm install" if "pnpm" in found else "yarn install" if "yarn" in found else "npm install"
        return EnvIssue(
            "missing_dependency", f"the lock file does not match package.json; update it with `{command}`"
        )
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
    """The guided retry for a fixable environment problem (sent before the check output, ADR 0050)."""
    if issue.kind == "package_build":
        name = issue.detail or "a package"
        return (
            f"This failure is an environment problem: pip could not build {name} from source. No ready-made wheel "
            "of that version exists for this sandbox's Python (`python --version`), and building it needs system "
            "libraries the sandbox does not have and cannot install. Choose a version, or an alternative package, "
            f"that has a wheel for this Python: `pip download {issue.detail or '<package>'} --only-binary=:all: "
            "--no-deps -d /tmp/wheels` shows whether one exists (for example, pygame-ce has wheels where pygame "
            "has none). Change the dependency file (requirements, pyproject.toml), install it, and run the checks "
            "again. If the package that fails is this project itself, fix its build configuration instead. Do not "
            "remove or skip tests, and do not make tests skip themselves when a package is missing. Then call "
            "finish()."
        )
    return (
        f"This failure looks like an environment problem: {issue.describe()}. If it is a third-party package, add it "
        "to the project's dependency file (requirements, pyproject.toml or package.json), install it, and run the "
        "checks again. If it is a module of this project, fix the import or the file name instead. Do not change "
        "unrelated code, and do not remove or skip tests. Then call finish()."
    )
