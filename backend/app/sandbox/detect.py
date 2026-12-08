"""Auto-detect verification commands (plan section 5.10).

Input is a snapshot of the repo root: the file names at the root, whether tests exist, and the contents of
package.json / pyproject.toml / .agent/agent.yaml. Pure logic, unit-tested.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from typing import Any

import yaml

STAGES = ("setup", "build", "lint", "typecheck", "test")
DEFAULT_TIMEOUTS = {"setup": 900, "build": 600, "lint": 300, "typecheck": 600, "test": 900}


@dataclass
class RepoSnapshot:
    root_files: set[str]
    has_tests_dir: bool = False
    has_test_files: bool = False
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


def _python(snap: RepoSnapshot, cfg: VerifyConfig) -> None:
    pyproject: dict[str, Any] = {}
    if snap.pyproject:
        try:
            pyproject = tomllib.loads(snap.pyproject)
        except tomllib.TOMLDecodeError:
            pyproject = {}
    reqs = sorted(f for f in snap.root_files if f.startswith("requirements") and f.endswith(".txt"))
    if "pyproject.toml" in snap.root_files and pyproject.get("project"):
        extras = (pyproject.get("project") or {}).get("optional-dependencies") or {}
        groups = pyproject.get("dependency-groups") or {}
        if "dev" in extras:
            cfg.setup.append('pip install -e ".[dev]"')
        else:
            cfg.setup.append("pip install -e .")
            if "dev" in groups:
                cfg.setup.append("pip install --group dev")
    elif reqs:
        main = "requirements.txt" if "requirements.txt" in reqs else reqs[0]
        cfg.setup.append(f"pip install -r {main}")
        for extra in reqs:
            if extra != main and ("dev" in extra or "test" in extra):
                cfg.setup.append(f"pip install -r {extra}")
    tool = pyproject.get("tool") or {}
    deps_text = (snap.pyproject or "") + " ".join(reqs)
    if (
        "ruff" in tool
        or "ruff.toml" in snap.root_files
        or ".ruff.toml" in snap.root_files
        or "ruff" in deps_text
    ):
        cfg.lint.append("ruff check .")
    if "mypy" in tool or "mypy.ini" in snap.root_files:
        cfg.typecheck.append("mypy .")
    if snap.has_tests_dir or snap.has_test_files:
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


def merge_settings(detected: VerifyConfig, override: dict[str, Any] | None) -> VerifyConfig:
    """Project settings win over the repo's agent.yaml and over detection (plan 5.10)."""
    if not override:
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
    for stage in STAGES:
        if stage in override and override[stage] is not None:
            setattr(cfg, stage, list(override[stage]))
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
