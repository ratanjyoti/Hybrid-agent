"""Auto-detect verification commands (plan section 5.10).

Input is a snapshot of the repo root: the file names at the root, whether tests exist, and the contents of
package.json / pyproject.toml / .agent/agent.yaml. Pure logic, unit-tested.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field, fields
from typing import Any

import yaml

STAGES = ("setup", "build", "lint", "typecheck", "test")
DEFAULT_TIMEOUTS = {"setup": 900, "build": 600, "lint": 300, "typecheck": 600, "test": 900}
# Extras or dependency groups that hold a project's test tools when dev does not (ADR 0015).
TEST_SETS = ("test", "tests", "testing")


@dataclass
class RepoSnapshot:
    root_files: set[str]
    has_tests_dir: bool = False
    has_test_files: bool = False
    # Python test files (test_*.py, *_test.py, .py files under tests/ or test/). None: an older sandbox did not say, so
    # any test file or folder counts, as before (ADR 0050).
    has_py_tests: bool | None = None
    package_json: str | None = None
    pyproject: str | None = None
    agent_yaml: str | None = None


@dataclass
class VerifyConfig:
    setup: list[str] = field(default_factory=list)
    build: list[str] = field(default_factory=list)
    lint: list[str] = field(default_factory=list)
    typecheck: list[str] = field(default_factory=list)
    test: list[str] = field(default_factory=list)
    test_narrow: str | None = None
    acceptance: list[str] = field(default_factory=list)
    timeouts: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_TIMEOUTS))
    source: str = "none"  # detected | agent.yaml | settings | none
    languages: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "setup": self.setup,
            "build": self.build,
            "lint": self.lint,
            "typecheck": self.typecheck,
            "test": self.test,
            "test_narrow": self.test_narrow,
            "timeouts": self.timeouts,
            "source": self.source,
            "languages": self.languages,
        }

    def is_empty(self) -> bool:
        return not any(getattr(self, s) for s in STAGES)

    def update_from(self, other: VerifyConfig) -> bool:
        """Take every value of `other`, in place: the verifier, the logic check and the tools share this object, so
        all of them see new checks at once (ADR 0050). True if something changed."""
        if self == other:
            return False
        for f in fields(self):
            value = getattr(other, f.name)
            setattr(self, f.name, value.copy() if isinstance(value, list | dict) else value)
        return True


def _req_name(spec: str) -> str:
    """The normalized distribution name of a requirement string (PEP 503), e.g. "Foo_Bar[x]>=1" -> "foo-bar"."""
    name = re.split(r"[\s\[<>=!~;@(]", spec.strip(), maxsplit=1)[0]
    return re.sub(r"[-_.]+", "-", name).lower()


def _group_names(groups: dict[str, Any], name: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """Package names in a PEP 735 dependency group, following `{include-group = ...}` entries."""
    out: set[str] = set()
    if name in seen:
        return out
    for item in groups.get(name) or []:
        if isinstance(item, str):
            out.add(_req_name(item))
        elif isinstance(item, dict) and isinstance(item.get("include-group"), str):
            out |= _group_names(groups, item["include-group"], seen | {name})
    return out


def _extra_names(extras: dict[str, Any], name: str, own: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """Package names in an optional-dependencies extra, following self-references such as "pkg[test]"."""
    out: set[str] = set()
    if name in seen:
        return out
    for spec in extras.get(name) or []:
        if not isinstance(spec, str):
            continue
        req = _req_name(spec)
        if req == own and (m := re.search(r"\[([^\]]*)\]", spec)):
            for sub in m.group(1).split(","):
                out |= _extra_names(extras, sub.strip(), own, seen | {name})
        else:
            out.add(req)
    return out


def _python(snap: RepoSnapshot, cfg: VerifyConfig) -> None:
    pyproject: dict[str, Any] = {}
    if snap.pyproject:
        try:
            pyproject = tomllib.loads(snap.pyproject)
        except tomllib.TOMLDecodeError:
            pyproject = {}
    reqs = sorted(f for f in snap.root_files if f.startswith("requirements") and f.endswith(".txt"))
    # Only Python tests make a pytest stage: pytest finds nothing in a JS project's tests and fails (exit code 5).
    has_tests = (
        snap.has_py_tests if snap.has_py_tests is not None else snap.has_tests_dir or snap.has_test_files
    )
    # Packages that setup installs, when the pyproject says (ADR 0015). None: unknown (requirement files are not read).
    installed: set[str] | None = None
    project = pyproject.get("project") or {}
    if "pyproject.toml" in snap.root_files and project:
        extras = project.get("optional-dependencies") or {}
        groups = pyproject.get("dependency-groups") or {}
        own = _req_name(str(project.get("name") or ""))
        installed = {_req_name(d) for d in project.get("dependencies") or [] if isinstance(d, str)}
        if "dev" in extras:
            cfg.setup.append('pip install -e ".[dev]"')
            installed |= _extra_names(extras, "dev", own)
        else:
            cfg.setup.append("pip install -e .")
            if "dev" in groups:
                cfg.setup.append("pip install --group dev")
                installed |= _group_names(groups, "dev")
        if has_tests and "pytest" not in installed:
            # Test tools kept apart from dev (click: [dependency-groups] tests = ["pytest"]).
            for name in TEST_SETS:
                if name in extras:
                    cfg.setup.append(f'pip install -e ".[{name}]"')
                    installed |= _extra_names(extras, name, own)
                    break
                if name in groups:
                    cfg.setup.append(f"pip install --group {name}")
                    installed |= _group_names(groups, name)
                    break
            if "pytest" not in installed:
                cfg.setup.append("pip install pytest")
                installed.add("pytest")
    elif reqs:
        main = "requirements.txt" if "requirements.txt" in reqs else reqs[0]
        cfg.setup.append(f"pip install -r {main}")
        for extra in reqs:
            if extra != main and ("dev" in extra or "test" in extra):
                cfg.setup.append(f"pip install -r {extra}")
    tool = pyproject.get("tool") or {}
    mypy_configured = "mypy" in tool or "mypy.ini" in snap.root_files
    if installed is None:
        deps_text = (snap.pyproject or "") + " ".join(reqs)
        use_ruff = (
            "ruff" in tool
            or "ruff.toml" in snap.root_files
            or ".ruff.toml" in snap.root_files
            or "ruff" in deps_text
        )
        use_mypy = mypy_configured
    else:
        # A check whose tool setup does not install fails before the agent changes anything (ADR 0015).
        use_ruff = "ruff" in installed
        use_mypy = mypy_configured and "mypy" in installed
    if use_ruff:
        # --no-fix: a project's `fix = true` must not let a check rewrite the user's files.
        cfg.lint.append("ruff check --no-fix .")
    if use_mypy:
        # `mypy .` would replace the project's own `files` list.
        cfg.typecheck.append("mypy" if (tool.get("mypy") or {}).get("files") else "mypy .")
    if has_tests:
        cfg.test.append("pytest -q -rA --junitxml=/tmp/ca-junit.xml")
        cfg.test_narrow = "pytest -q -rA --junitxml=/tmp/ca-junit.xml {target}"


def _node(snap: RepoSnapshot, cfg: VerifyConfig) -> None:
    try:
        pkg = json.loads(snap.package_json or "{}")
    except json.JSONDecodeError:
        pkg = {}
    files = snap.root_files
    if "pnpm-lock.yaml" in files:
        pm, install = "pnpm", "pnpm install --frozen-lockfile"
    elif "yarn.lock" in files:
        pm, install = "yarn", "yarn install --frozen-lockfile"
    elif "package-lock.json" in files:
        pm, install = "npm", "npm ci"
    else:
        pm, install = "npm", "npm install"
    cfg.setup.append(install)
    scripts = pkg.get("scripts") or {}
    run = "npm run" if pm == "npm" else pm
    if "lint" in scripts:
        cfg.lint.append(f"{run} lint")
    if "typecheck" in scripts:
        cfg.typecheck.append(f"{run} typecheck")
    elif "tsconfig.json" in files:
        cfg.typecheck.append("npx tsc --noEmit")
    test_script = str(scripts.get("test", ""))
    if test_script and "no test specified" not in test_script:
        cfg.test.append(f"{run} test" if pm != "npm" else "npm test")
        cfg.test_narrow = f"{run} test -- {{target}}" if pm == "npm" else f"{run} test {{target}}"
    if "build" in scripts:
        cfg.build.append(f"{run} build")


def _from_yaml(text: str) -> VerifyConfig | None:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    cfg = VerifyConfig(source="agent.yaml")
    for stage in STAGES:
        value = data.get(stage) or []
        if isinstance(value, str):
            value = [value]
        setattr(cfg, stage, [str(v) for v in value])
    if isinstance(data.get("test_narrow"), str):
        cfg.test_narrow = data["test_narrow"]
    if isinstance(data.get("timeouts"), dict):
        cfg.timeouts.update({k: int(v) for k, v in data["timeouts"].items() if k in DEFAULT_TIMEOUTS})
    return cfg


def detect(snap: RepoSnapshot) -> VerifyConfig:
    languages = []
    if "pyproject.toml" in snap.root_files or any(f.startswith("requirements") for f in snap.root_files):
        languages.append("python")
    if "package.json" in snap.root_files:
        languages.append("typescript" if "tsconfig.json" in snap.root_files else "javascript")

    if snap.agent_yaml:
        cfg = _from_yaml(snap.agent_yaml)
        if cfg is not None:
            cfg.languages = languages
            return cfg
    cfg = VerifyConfig(source="detected", languages=languages)
    if "python" in languages:
        _python(snap, cfg)
    if "package.json" in snap.root_files:
        _node(snap, cfg)
    if cfg.is_empty():
        cfg.source = "none"
    return cfg


NODE_MANAGERS = ("npm", "pnpm", "yarn")


def _node_installer(command: str) -> str | None:
    """The package manager of a Node install command ("npm ci", "yarn install --frozen-lockfile"), else None."""
    words = command.split()
    if len(words) >= 2 and words[0] in NODE_MANAGERS and words[1] in {"install", "ci"}:
        return words[0]
    return None


def grow(base: VerifyConfig, fresh: VerifyConfig) -> VerifyConfig:
    """`base` with the commands `fresh` adds: during a session the checks can grow, never shrink (ADR 0050).

    The files detection reads are files the agent edits. A requirements file or the first tests it writes add checks;
    deleting a file, or writing an .agent/agent.yaml, does not take a check away or replace one. A Node install the
    checks already run stays: their own `npm install` writes the package-lock.json that would turn it into `npm ci`,
    which then fails on every later change to package.json.
    """
    cfg = _copy(fresh if base.is_empty() else base)
    if base.is_empty():
        return cfg
    cfg.test_narrow = base.test_narrow or fresh.test_narrow
    cfg.languages += [x for x in fresh.languages if x not in cfg.languages]
    for stage in STAGES:
        have: list[str] = getattr(cfg, stage)
        installers = {_node_installer(c) for c in have} - {None}
        for command in getattr(fresh, stage):
            if command in have or (stage == "setup" and _node_installer(command) in installers):
                continue
            have.append(command)
    return cfg


def _copy(cfg: VerifyConfig) -> VerifyConfig:
    """A copy that shares no list or dict with `cfg`."""
    out = VerifyConfig()
    out.update_from(cfg)
    return out


def merge_settings(detected: VerifyConfig, override: dict[str, Any] | None) -> VerifyConfig:
    """Project settings win over the repo's agent.yaml and over detection (plan 5.10), stage by stage.

    A stage that is missing, null or empty keeps what was detected, as the settings page promises (ADR 0043). So a
    stored override whose stages are all empty, which the settings page saved before that fix, changes nothing.
    """
    override = override or {}
    stages = {s: list(override[s]) for s in STAGES if override.get(s)}
    if not stages and not override.get("test_narrow"):
        return detected
    cfg = VerifyConfig(
        setup=list(detected.setup),
        build=list(detected.build),
        lint=list(detected.lint),
        typecheck=list(detected.typecheck),
        test=list(detected.test),
        test_narrow=detected.test_narrow,
        timeouts=dict(detected.timeouts),
        source="settings",
        languages=list(detected.languages),
    )
    for stage, commands in stages.items():
        setattr(cfg, stage, commands)
    if override.get("test_narrow"):
        cfg.test_narrow = override["test_narrow"]
    return cfg


def config_from_dict(data: dict[str, Any] | None) -> VerifyConfig:
    data = data or {}
    cfg = VerifyConfig(
        source=str(data.get("source", "settings")), languages=list(data.get("languages") or [])
    )
    for stage in STAGES:
        setattr(cfg, stage, list(data.get(stage) or []))
    cfg.test_narrow = data.get("test_narrow")
    if isinstance(data.get("timeouts"), dict):
        cfg.timeouts.update(data["timeouts"])
    return cfg
