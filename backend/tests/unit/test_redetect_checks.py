"""ADR 0050: checks detected again from the worktree, and pip build failures as a fixable environment problem."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import Any

import pytest

from app.agent.envcheck import classify, fix_message
from app.agent.logic_check import CaseResult, LogicChecker, LogicState, runner_for
from app.agent.runner import SandboxHandle
from app.agent.schemas import LogicTest
from app.agent.tools.runtime import ToolContext, ToolError, ToolRuntime
from app.agent.tools.specs import RunTestsArgs, tool_names
from app.agent.verifier import NO_CHECKS, Verifier
from app.events.writer import MemoryEventSink
from app.llm.client import ToolCall
from app.registry.schema import LogicCheckSettings
from app.sandbox.detect import RepoSnapshot, VerifyConfig, detect, grow
from app.sandbox.manager import ExecResult, SandboxError
from app.sandbox.workspace import worktree_verify

ROOT = "/workspace/.worktrees/01SESSION"

# What `pip install -r requirements.txt` printed in the sandbox (Python 3.15, pygame 2.6.1 has no wheel for it).
PYGAME_BUILD = """Defaulting to user installation because normal site-packages is not writeable
Collecting pygame>=2.0.0 (from -r requirements.txt (line 1))
  Using cached pygame-2.6.1.tar.gz (14.8 MB)
  Getting requirements to build wheel: finished with status 'error'
  error: subprocess-exited-with-error

  × Getting requirements to build wheel did not run successfully.
  │ exit code: 1
  ╰─> [55 lines of output]
      Hunting dependencies...
      /bin/sh: 1: sdl2-config: not found
      /bin/sh: 1: pkg-config: not found
      WARNING: "pkg-config freetype2" failed!
      RuntimeError: Unable to run "sdl-config". Please make sure a development version of SDL is installed.
      [end of output]

  note: This error originates from a subprocess, and is likely not a problem with pip.
ERROR: Failed to build 'pygame' when getting requirements to build wheel
"""


# ---------------------------------------------------------------- envcheck
def test_a_package_pip_cannot_build_is_a_fixable_environment_problem() -> None:
    issue = classify("setup", PYGAME_BUILD)
    assert issue is not None
    assert (issue.kind, issue.detail, issue.fixable) == ("package_build", "pygame", True)
    text = fix_message(issue)
    assert "pip download pygame --only-binary=:all:" in text
    assert "skip" in text and "finish()" in text


@pytest.mark.parametrize(
    ("output", "name"),
    [
        (
            "Building wheel for numpy (pyproject.toml) ... error\nERROR: Failed building wheel for numpy\n",
            "numpy",
        ),
        (
            "ERROR: Could not build wheels for pycairo, which is required to install pyproject.toml-based",
            "pycairo",
        ),
        (
            "error: failed-wheel-build-for-install\n\n× Failed to build installable wheels for some "
            "pyproject.toml based projects\n╰─> pygame\n",
            "pygame",
        ),
        (
            "error: metadata-generation-failed\n\n× Encountered error while generating package metadata.\n"
            "╰─> See above for output.\n",
            "",
        ),
    ],
)
def test_older_and_newer_pip_build_messages(output: str, name: str) -> None:
    issue = classify("setup", output)
    assert issue is not None and issue.kind == "package_build" and issue.detail == name
    assert f"pip download {name or '<package>'} --only-binary" in fix_message(issue)


def test_other_environment_rules_are_unchanged() -> None:
    tool = classify("build", "sh: 1: protoc: not found\n")
    assert tool is not None and (tool.kind, tool.fixable) == ("missing_tool", False)
    dep = classify("test", "bash: line 1: pytest: command not found\n")
    assert dep is not None and dep.kind == "missing_dependency"
    module = classify("test", "ModuleNotFoundError: No module named 'pygame'\n")
    assert module is not None and (module.kind, module.detail) == ("missing_dependency", "module pygame")
    net = classify("setup", PYGAME_BUILD + "\nCould not fetch URL https://pypi.org/simple/pygame/")
    assert net is not None and net.kind == "network"  # no network comes first: the agent cannot fix it
    assert classify("test", "AssertionError: 3 != 5") is None


# ---------------------------------------------------------------- the shared config
def test_update_from_changes_the_shared_object_in_place() -> None:
    shared = VerifyConfig()
    fresh = VerifyConfig(
        setup=["pip install -r requirements.txt"], test=["pytest -q"], source="detected", languages=["python"]
    )
    assert shared.update_from(fresh) is True
    assert shared.setup == ["pip install -r requirements.txt"] and shared.source == "detected"
    assert shared.languages == ["python"]
    fresh.setup.append("pip install x")  # a copy, not the same list
    assert shared.setup == ["pip install -r requirements.txt"]
    assert shared.update_from(VerifyConfig(**{**shared.__dict__})) is False


# ---------------------------------------------------------------- a fake sandbox
class FakeSandbox:
    """Answers fileops (the snapshot), sh/exec (setup marker, junit report) and exec_stream (the checks)."""

    def __init__(
        self, snapshot: dict[str, Any] | Exception, results: dict[str, ExecResult] | None = None
    ) -> None:
        self.snapshot = snapshot
        self.results = results or {}
        self.snapshots = 0
        self.ran: list[str] = []

    async def fileops(self, container: Any, request: dict[str, Any], **_: Any) -> dict[str, Any]:
        assert request == {"op": "snapshot", "root": ROOT}
        self.snapshots += 1
        if isinstance(self.snapshot, Exception):
            raise self.snapshot
        return self.snapshot

    async def sh(self, container: Any, script: str, **_: Any) -> ExecResult:
        if "sha1sum" in script:
            return ExecResult(0, "0123456789abcdef0123  -\n")
        if script.startswith("test -f"):
            return ExecResult(1, "")  # no setup marker yet: setup runs
        return ExecResult(0, "")

    async def exec(self, container: Any, cmd: list[str], **_: Any) -> ExecResult:
        return ExecResult(0, "{}")

    async def exec_stream(self, container: Any, command: str, **_: Any) -> ExecResult:
        self.ran.append(command)
        await asyncio.sleep(0)
        return self.results.get(command, ExecResult(0, "ok"))

    async def kill(self, exec_key: str, grace_s: float = 1.0) -> bool:
        return True


def game_snapshot(**extra: Any) -> dict[str, Any]:
    """A project that started empty, after the executor wrote requirements.txt and tests/."""
    return {
        "ok": True,
        "root_files": ["main.py", "requirements.txt", "snaek", "tests"],
        "has_tests_dir": True,
        "has_test_files": True,
        "file_count": 6,
        "package_json": None,
        "pyproject": None,
        "agent_yaml": None,
        **extra,
    }


PYTEST = "pytest -q -rA --junitxml=/tmp/ca-junit.xml"


async def test_worktree_verify_detects_and_keeps_the_project_settings_on_top() -> None:
    box = FakeSandbox(game_snapshot())
    cfg = await worktree_verify(box, None, ROOT, VerifyConfig(), None)  # type: ignore[arg-type]
    assert cfg.setup == ["pip install -r requirements.txt"]
    assert cfg.test == [PYTEST] and cfg.test_narrow == PYTEST + " {target}"
    assert (cfg.source, cfg.languages) == ("detected", ["python"])

    override = {"test": ["python -m unittest -v"]}
    own = await worktree_verify(box, None, ROOT, VerifyConfig(), override)  # type: ignore[arg-type]
    assert own.test == ["python -m unittest -v"] and own.setup == ["pip install -r requirements.txt"]
    assert own.source == "settings"


async def test_refresh_fills_the_checks_of_a_project_that_started_empty() -> None:
    box = FakeSandbox(game_snapshot())
    stored = VerifyConfig()  # verify_detected of an empty project: source "none"
    handle = SandboxHandle(box, None, ROOT, stored)  # type: ignore[arg-type]
    assert await handle.refresh_verify() is True
    assert handle.verify is stored and stored.setup == ["pip install -r requirements.txt"]
    assert await handle.refresh_verify() is False  # nothing changed since


@pytest.mark.parametrize(
    "failure",
    [{"ok": False, "error": "bad_root", "message": "gone"}, SandboxError("sandbox_gone", "stopped")],
)
async def test_refresh_keeps_the_checks_when_detection_fails(failure: Any) -> None:
    stored = VerifyConfig(test=["npm test"], source="detected", languages=["javascript"])
    handle = SandboxHandle(FakeSandbox(failure), None, ROOT, stored)  # type: ignore[arg-type]
    assert await handle.refresh_verify() is False
    assert stored.test == ["npm test"] and stored.source == "detected"


# ---------------------------------------------------------------- the verifier
def _verifier(box: FakeSandbox, cfg: VerifyConfig, *, refresh: bool) -> Verifier:
    handle = SandboxHandle(box, None, ROOT, cfg)  # type: ignore[arg-type]
    return Verifier(
        box,  # type: ignore[arg-type]
        None,
        ROOT,
        cfg,
        events=MemoryEventSink(),
        cancel=asyncio.Event(),
        sessionmaker=None,
        refresh=handle.refresh_verify if refresh else None,
    )


async def test_the_verifier_runs_checks_the_run_has_just_added() -> None:
    box = FakeSandbox(game_snapshot(), {"pip install -r requirements.txt": ExecResult(1, PYGAME_BUILD)})
    report = await _verifier(box, VerifyConfig(), refresh=True).run("t1", "r1", [])
    assert not report.no_checks
    assert box.ran == ["pip install -r requirements.txt"]  # stops at the failed setup
    failed = report.failed
    assert failed is not None and failed.stage == "setup"
    issue = classify(failed.stage, failed.excerpt)
    assert issue is not None and (issue.kind, issue.detail) == ("package_build", "pygame")


async def test_the_verifier_goes_on_to_the_tests_once_setup_passes() -> None:
    box = FakeSandbox(game_snapshot())
    report = await _verifier(box, VerifyConfig(), refresh=True).run("t1", "r1", [])
    assert box.ran == ["pip install -r requirements.txt", PYTEST]
    assert report.failed is None and [s.stage for s in report.stages] == ["setup", "test"]


async def test_without_refresh_an_empty_project_still_has_no_checks() -> None:
    box = FakeSandbox(game_snapshot())
    report = await _verifier(box, VerifyConfig(), refresh=False).run("t1", "r1", [])
    assert report.no_checks and box.ran == [] and box.snapshots == 0
    assert report.stages[0].excerpt == NO_CHECKS


# ---------------------------------------------------------------- the logic check and the run_tests tool
def test_the_logic_check_reads_its_runner_from_the_current_checks() -> None:
    cfg = VerifyConfig()
    checker = LogicChecker(
        settings=LogicCheckSettings(),
        manager=None,  # type: ignore[arg-type]
        container=None,
        root=ROOT,
        cfg=cfg,
        verifier=None,  # type: ignore[arg-type]
        utility_call=None,  # type: ignore[arg-type]
    )
    assert checker.runner is None
    cfg.update_from(VerifyConfig(test=[PYTEST], test_narrow=PYTEST + " {target}", languages=["python"]))
    runner = checker.runner
    assert runner is not None and (runner.language, runner.style) == ("python", "pytest")


async def test_run_tests_looks_for_a_test_command_again_before_it_gives_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = VerifyConfig()
    calls: list[str] = []

    async def refresh() -> bool:
        calls.append("refresh")
        return cfg.update_from(VerifyConfig(test=["python -m unittest -v"], languages=["python"]))

    async def nothing() -> bool:
        calls.append("nothing")
        return False

    def runtime(hook: Any) -> ToolRuntime:
        ctx = ToolContext(
            manager=None,  # type: ignore[arg-type]
            container=None,
            root=ROOT,
            run_id="r1",
            events=MemoryEventSink(),
            verify=cfg,
            cancel=asyncio.Event(),
            refresh_verify=hook,
        )
        return ToolRuntime(ctx, tool_names("open_executor"))

    call = ToolCall("c1", "run_tests", "{}", {})
    with pytest.raises(ToolError):
        await runtime(nothing)._t_run_tests(call, RunTestsArgs())
    assert calls == ["nothing"]

    rt = runtime(refresh)
    ran: list[str] = []

    async def sh(script: str, timeout_s: float = 60) -> ExecResult:
        return ExecResult(0, "")

    async def stream(call: ToolCall, command: str, workdir: str, timeout_s: float) -> tuple[ExecResult, bool]:
        ran.append(command)
        return ExecResult(0, "Ran 2 tests in 0.01s\n\nOK\n"), False

    monkeypatch.setattr(rt, "_sh", sh)
    monkeypatch.setattr(rt, "_stream", stream)
    result = await rt._t_run_tests(call, RunTestsArgs())
    assert ran == ["python -m unittest -v"] and result.status == "ok"
    await rt._t_run_tests(call, RunTestsArgs())
    assert calls == ["nothing", "refresh"]  # a known test command is not looked for again


# ---------------------------------------------------------------- review fixes: the checks only grow
def test_checks_grow_but_the_agents_edits_never_remove_or_replace_one() -> None:
    base = VerifyConfig(
        setup=["pip install -r requirements.txt"],
        test=[PYTEST],
        test_narrow=PYTEST + " {target}",
        source="detected",
        languages=["python"],
    )
    # The agent wrote .agent/agent.yaml with a test command that always passes, and deleted requirements.txt.
    cheat = VerifyConfig(test=["true"], source="agent.yaml")
    cfg = grow(base, cheat)
    assert cfg.setup == ["pip install -r requirements.txt"] and cfg.test == [PYTEST, "true"]
    assert cfg.test_narrow == PYTEST + " {target}" and cfg.source == "detected"
    # A package.json added next to it: its install and test commands join.
    node = VerifyConfig(setup=["npm install"], test=["npm test"], languages=["javascript"])
    both = grow(cfg, node)
    assert both.setup == ["pip install -r requirements.txt", "npm install"]
    assert both.test == [PYTEST, "true", "npm test"] and both.languages == ["python", "javascript"]
    assert base.test == [PYTEST]  # base itself is not changed


def test_a_lock_file_the_checks_wrote_does_not_turn_npm_install_into_npm_ci() -> None:
    base = VerifyConfig(
        setup=["npm install"], build=["npm run build"], source="detected", languages=["typescript"]
    )
    fresh = VerifyConfig(
        setup=["npm ci"], build=["npm run build"], source="detected", languages=["typescript"]
    )
    assert grow(base, fresh).setup == ["npm install"]
    first = grow(VerifyConfig(), fresh)  # nothing before: what detection says, as copies
    assert first.setup == ["npm ci"] and first.setup is not fresh.setup


async def test_refresh_keeps_npm_install_after_its_own_lock_file_appears() -> None:
    snap = game_snapshot(
        root_files=["package.json", "package-lock.json", "src"],
        has_tests_dir=False,
        has_test_files=False,
        has_py_tests=False,
        package_json='{"scripts": {"build": "next build"}}',
    )
    stored = VerifyConfig(
        setup=["npm install"], build=["npm run build"], source="detected", languages=["javascript"]
    )
    handle = SandboxHandle(FakeSandbox(snap), None, ROOT, stored)  # type: ignore[arg-type]
    assert await handle.refresh_verify() is False
    assert stored.setup == ["npm install"]


def test_only_python_tests_make_a_pytest_stage() -> None:
    files = {"package.json", "requirements.txt", "src"}
    pkg = '{"scripts": {"test": "jest"}}'
    js = detect(RepoSnapshot(files, has_test_files=True, has_py_tests=False, package_json=pkg))
    assert js.test == ["npm test"] and js.setup == ["pip install -r requirements.txt", "npm install"]
    old = detect(RepoSnapshot(files, has_test_files=True, package_json=pkg))  # an older sandbox: as before
    assert old.test == [PYTEST, "npm test"]
    py = detect(RepoSnapshot({"requirements.txt"}, has_tests_dir=True, has_py_tests=True))
    assert py.test == [PYTEST]


async def test_the_snapshot_flag_for_python_tests_reaches_detection() -> None:
    box = FakeSandbox(game_snapshot(has_py_tests=False))
    cfg = await worktree_verify(box, None, ROOT, VerifyConfig(), None)  # type: ignore[arg-type]
    assert cfg.setup == ["pip install -r requirements.txt"] and cfg.test == []


FILEOPS = Path(__file__).resolve().parents[2].parent / "sandbox" / "agent-tools" / "fileops.py"


@pytest.mark.skipif(
    not FILEOPS.is_file(), reason="sandbox/agent-tools is not mounted (mount ./sandbox at /sandbox)"
)
def test_the_sandbox_snapshot_tells_python_tests_apart(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("ca_fileops_redetect", FILEOPS)
    assert spec is not None and spec.loader is not None
    fileops = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fileops)
    for rel, text in {"package.json": "{}", "src/a.test.js": "", "tests/helpers.js": ""}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, newline="\n")
    snap = fileops.op_snapshot({"root": str(tmp_path)})
    assert snap["has_test_files"] and snap["has_tests_dir"] and snap["has_py_tests"] is False
    (tmp_path / "tests" / "conftest.py").write_text("", newline="\n")
    assert fileops.op_snapshot({"root": str(tmp_path)})["has_py_tests"] is True
    assert [fileops._is_py_test(p) for p in ("pkg/test_a.py", "a_test.py", "test/x.py", "src/b.py")] == [
        True,
        True,
        True,
        False,
    ]
    # A big repository: its tests come after 20,000 other files, and still count.
    (tmp_path / "data").mkdir()
    for n in range(20_005):
        (tmp_path / "data" / f"{n}.csv").touch()
    (tmp_path / "tests" / "conftest.py").unlink()
    (tmp_path / "tests" / "test_app.py").write_text("", newline="\n")
    assert fileops.op_snapshot({"root": str(tmp_path)})["has_py_tests"] is True


def test_the_narrowed_command_picks_the_language_of_the_logic_check_runner() -> None:
    mixed = VerifyConfig(
        test=["npm test"], test_narrow="npm test -- {target}", languages=["python", "javascript"]
    )
    runner = runner_for(mixed)
    assert runner is not None and (runner.language, runner.ext) == ("node", ".js")
    py = VerifyConfig(test=[PYTEST], test_narrow=PYTEST + " {target}", languages=["javascript"])
    runner = runner_for(py)
    assert runner is not None and (runner.language, runner.style) == ("python", "pytest")


class _Recorder:
    def __init__(self) -> None:
        self.stages: list[Any] = []

    async def started(self, *_: Any) -> None:
        raise AssertionError("no case may run without a runner")

    async def record(self, task_id: str, run_id: str | None, stage: Any) -> None:
        self.stages.append(stage)


async def test_earlier_cases_without_a_runner_ask_for_a_review_instead_of_crashing() -> None:
    recorder = _Recorder()
    checker = LogicChecker(
        settings=LogicCheckSettings(mode="always"),
        manager=None,  # type: ignore[arg-type]
        container=None,
        root=ROOT,
        cfg=VerifyConfig(),  # no way to run a single test file
        verifier=recorder,  # type: ignore[arg-type]
        utility_call=None,  # type: ignore[arg-type]
    )
    case = CaseResult(1, LogicTest(code="def test_x():\n    assert False\n"), "tests/test_x.py", "", "failed")
    result = await checker.check(
        task_id="t1",
        run_id="r1",
        task_type="feature",
        risk_tags=[],
        request="r",
        title="t",
        description="",
        acceptance=[],
        checks="",
        diff="diff --git a/a.py b/a.py\n+x = 1\n",
        state=LogicState(confirmed=[case]),
        deep=False,
        exclude=(),
    )
    assert result.status == "insufficient" and "can no longer run" in result.stage.excerpt  # type: ignore[union-attr]
    assert recorder.stages and result.review_reason


# ---------------------------------------------------------------- review fixes: envcheck
def test_the_projects_own_editable_build_stays_a_code_failure() -> None:
    pip25 = (
        "  × Getting requirements to build editable did not run successfully.\n"
        "ERROR: Failed to build 'myapp' when getting requirements to build editable\n"
    )
    assert classify("setup", pip25) is None
    pip23 = (
        "  Building editable for myapp (pyproject.toml) ... error\n  ERROR: Failed building editable for myapp\n"
        "ERROR: Could not build wheels for myapp, which is required to install pyproject.toml-based projects\n"
    )
    assert classify("setup", pip23) is None
    dep = classify("setup", pip23 + "ERROR: Failed building wheel for pygame\n")
    assert dep is not None and (dep.kind, dep.detail) == ("package_build", "pygame")
    # The project installs fine, a dependency does not: still the dependency.
    mixed = "Getting requirements to build editable ... done\n" + PYGAME_BUILD
    issue = classify("setup", mixed)
    assert issue is not None and (issue.kind, issue.detail) == ("package_build", "pygame")


@pytest.mark.parametrize(
    ("output", "command"),
    [
        (
            "npm error `npm ci` can only install packages when your package.json and package-lock.json or "
            "npm-shrinkwrap.json are in sync. Please update your lock file with `npm install` before continuing.",
            "npm install",
        ),
        (
            "error Your lockfile needs to be updated, but yarn was run with `--frozen-lockfile`.",
            "yarn install",
        ),
        (
            ' ERR_PNPM_OUTDATED_LOCKFILE  Cannot install with "frozen-lockfile" because pnpm-lock.yaml is not up to date',
            "pnpm install",
        ),
    ],
)
def test_a_stale_lock_file_is_a_fixable_problem(output: str, command: str) -> None:
    issue = classify("setup", output)
    assert issue is not None and issue.fixable and f"`{command}`" in issue.detail


async def test_an_agent_yaml_written_in_a_session_adds_checks_but_does_not_replace_them() -> None:
    box = FakeSandbox(game_snapshot(agent_yaml='test: ["true"]\n'))
    session = await worktree_verify(box, None, ROOT, VerifyConfig(), None, own_yaml=False)  # type: ignore[arg-type]
    assert session.setup == ["pip install -r requirements.txt"] and session.test == [PYTEST, "true"]
    # The project's own agent.yaml (there at import) still replaces detection, as plan 5.10 says.
    own = await worktree_verify(box, None, ROOT, VerifyConfig(), None)  # type: ignore[arg-type]
    assert own.setup == [] and own.test == ["true"] and own.source == "agent.yaml"
