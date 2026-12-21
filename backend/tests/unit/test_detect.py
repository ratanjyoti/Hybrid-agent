"""Verification-command detection (plan section 5.10) and output truncation."""

from __future__ import annotations

import json

from app.sandbox.detect import RepoSnapshot, config_from_dict, detect, merge_settings
from app.sandbox.output import OutputBuffer, truncate_for_model


def test_python_pyproject_with_dev_extra() -> None:
    pyproject = """
[project]
name = "x"
[project.optional-dependencies]
dev = ["pytest", "ruff"]
[tool.ruff]
line-length = 100
[tool.mypy]
strict = true
"""
    cfg = detect(RepoSnapshot({"pyproject.toml", "src"}, has_tests_dir=True, pyproject=pyproject))
    assert cfg.source == "detected"
    assert cfg.languages == ["python"]
    assert cfg.setup == ['pip install -e ".[dev]"']
    assert cfg.lint == ["ruff check --no-fix ."]
    # mypy is configured but setup does not install it: `mypy .` would fail on the untouched repo (ADR 0015).
    assert cfg.typecheck == []
    assert cfg.test[0].startswith("pytest")
    assert cfg.test_narrow and "{target}" in cfg.test_narrow


def test_python_test_group_apart_from_dev() -> None:
    """click's layout: dev has ruff and tox, pytest is in a `tests` group, mypy in a `typing` group."""
    pyproject = """
[project]
name = "click"
dependencies = []
[dependency-groups]
dev = ["ruff", "tox"]
tests = ["pytest"]
typing = ["mypy", "pyright"]
[tool.mypy]
files = ["src"]
[tool.ruff]
fix = true
"""
    cfg = detect(RepoSnapshot({"pyproject.toml", "src", "tests"}, has_tests_dir=True, pyproject=pyproject))
    assert cfg.setup == ["pip install -e .", "pip install --group dev", "pip install --group tests"]
    assert cfg.lint == ["ruff check --no-fix ."]
    assert cfg.typecheck == []
    assert cfg.test[0].startswith("pytest")


def test_python_mypy_installed_uses_its_files_list() -> None:
    pyproject = """
[project]
name = "x"
[project.optional-dependencies]
dev = ["pytest", "mypy>=1"]
[tool.mypy]
files = ["src"]
"""
    cfg = detect(RepoSnapshot({"pyproject.toml"}, has_tests_dir=True, pyproject=pyproject))
    assert cfg.typecheck == ["mypy"]
    assert cfg.lint == []


def test_python_tests_without_declared_pytest() -> None:
    pyproject = '[project]\nname = "x"\ndependencies = ["requests"]\n'
    cfg = detect(RepoSnapshot({"pyproject.toml"}, has_test_files=True, pyproject=pyproject))
    assert cfg.setup == ["pip install -e .", "pip install pytest"]


def test_python_extra_and_group_references_are_followed() -> None:
    extra = """
[project]
name = "My_Pkg"
[project.optional-dependencies]
test = ["PyTest>=8"]
dev = ["my-pkg[test]", "Ruff"]
"""
    cfg = detect(RepoSnapshot({"pyproject.toml"}, has_tests_dir=True, pyproject=extra))
    assert cfg.setup == ['pip install -e ".[dev]"']
    assert cfg.lint == ["ruff check --no-fix ."]
    group = """
[project]
name = "x"
[dependency-groups]
tests = ["pytest"]
dev = [{include-group = "tests"}, "ruff"]
"""
    cfg = detect(RepoSnapshot({"pyproject.toml"}, has_tests_dir=True, pyproject=group))
    assert cfg.setup == ["pip install -e .", "pip install --group dev"]


def test_python_requirements_only() -> None:
    cfg = detect(RepoSnapshot({"requirements.txt", "requirements-dev.txt", "app.py"}, has_test_files=True))
    assert cfg.setup == ["pip install -r requirements.txt", "pip install -r requirements-dev.txt"]
    assert cfg.test


def test_node_pnpm() -> None:
    pkg = json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run", "build": "next build"}})
    cfg = detect(RepoSnapshot({"package.json", "pnpm-lock.yaml", "tsconfig.json"}, package_json=pkg))
    assert cfg.languages == ["typescript"]
    assert cfg.setup == ["pnpm install --frozen-lockfile"]
    assert cfg.lint == ["pnpm lint"]
    assert cfg.typecheck == ["npx tsc --noEmit"]
    assert cfg.test == ["pnpm test"]
    assert cfg.build == ["pnpm build"]


def test_node_npm_default_test_script_is_ignored() -> None:
    pkg = json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})
    cfg = detect(RepoSnapshot({"package.json", "package-lock.json"}, package_json=pkg))
    assert cfg.setup == ["npm ci"]
    assert cfg.test == []


def test_agent_yaml_wins_over_detection() -> None:
    yaml_text = "setup: make deps\ntest:\n  - make test\ntimeouts:\n  test: 60\n"
    cfg = detect(RepoSnapshot({"pyproject.toml", "package.json"}, agent_yaml=yaml_text, package_json="{}"))
    assert cfg.source == "agent.yaml"
    assert cfg.setup == ["make deps"]
    assert cfg.test == ["make test"]
    assert cfg.timeouts["test"] == 60


def test_settings_override_and_roundtrip() -> None:
    detected = detect(RepoSnapshot({"requirements.txt"}, has_tests_dir=True))
    merged = merge_settings(detected, {"test": ["pytest -x"], "setup": [], "build": None})
    assert merged.source == "settings"
    assert merged.test == ["pytest -x"]
    # An empty or null stage keeps the detected commands (ADR 0043).
    assert merged.setup == detected.setup == ["pip install -r requirements.txt"]
    again = config_from_dict(merged.to_dict())
    assert again.test == ["pytest -x"] and again.source == "settings"


def test_settings_with_only_empty_stages_change_nothing() -> None:
    """What the settings page saved before ADR 0043 (every box empty) is no override at all."""
    pyproject = '[project]\nname = "x"\n[project.optional-dependencies]\ndev = ["pytest", "ruff"]\n'
    detected = detect(RepoSnapshot({"pyproject.toml"}, has_tests_dir=True, pyproject=pyproject))
    saved = {"setup": [], "build": [], "lint": [], "typecheck": [], "test": [], "test_narrow": None}
    for override in (saved, {}, None):
        merged = merge_settings(detected, override)
        assert merged.source == "detected"
        assert merged.setup == ['pip install -e ".[dev]"']
        assert merged.lint == ["ruff check --no-fix ."]
        assert merged.test and not merged.is_empty()


def test_settings_test_narrow_alone_is_an_override() -> None:
    detected = detect(RepoSnapshot({"requirements.txt"}, has_tests_dir=True))
    merged = merge_settings(detected, {"test_narrow": "pytest -q {target}"})
    assert merged.source == "settings"
    assert merged.test_narrow == "pytest -q {target}"
    assert merged.test == detected.test


def test_empty_repo_has_no_commands() -> None:
    cfg = detect(RepoSnapshot({"README.md"}))
    assert cfg.source == "none"
    assert cfg.is_empty()


def test_truncate_for_model() -> None:
    short = "a" * 100
    assert truncate_for_model(short) == short
    long = "h" * 2000 + "m" * 5000 + "t" * 8000
    out = truncate_for_model(long)
    assert out.startswith("h" * 2000)
    assert out.endswith("t" * 8000)
    assert "5000 characters omitted" in out


def test_output_buffer_keeps_head_and_tail() -> None:
    buf = OutputBuffer(head=10, tail=10)
    for _ in range(100):
        buf.append("0123456789")
    text = buf.text()
    assert buf.total == 1000
    assert text.startswith("0123456789")
    assert text.endswith("0123456789")
    assert "980 characters omitted" in text
    small = OutputBuffer(head=10, tail=10)
    small.append("abc")
    assert small.text() == "abc"
