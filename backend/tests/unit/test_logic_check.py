"""ADR 0016: the logic check's pure parts (which tasks, how a single test file runs, how a run is read, what the
executor is told) and the FakeModel's steps for it."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.agent.logic_check import (
    CONFIRM_MARK,
    CONTRACT_MARK,
    HUNT_MARK,
    CaseResult,
    FileRunner,
    changed_paths,
    changes_source,
    check_file_path,
    check_reason,
    classify_run,
    contract_message,
    hunt_message,
    is_test_path,
    runner_for,
    summary_note,
    violation_feedback,
)
from app.agent.schemas import Contract, LogicTest, Requirement
from app.agent.session_turn import UTILITY_TIMEOUT_S
from app.llm.fake import FakeModel
from app.registry.schema import LogicCheckSettings
from app.sandbox.detect import VerifyConfig

DIFF = """diff --git a/calc.py b/calc.py
--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
diff --git a/tests/test_calc.py b/tests/test_calc.py
--- a/tests/test_calc.py
+++ b/tests/test_calc.py
@@ -1 +1,2 @@
+# more
"""
DOCS_DIFF = """diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1 @@
-# Calc
+# Calculator
"""
PY = FileRunner("python", "pytest", "pytest -q {target}", ".py")
TS = FileRunner("node", "vitest", "npm test -- {target}", ".ts")


def contract() -> Contract:
    return Contract(
        requirements=[Requirement(id="R1", text="add(a, b) returns a + b, negative numbers included")],
        assumptions=["inputs are numbers"],
    )


@pytest.mark.parametrize(
    ("path", "is_test"),
    [
        ("tests/test_calc.py", True),
        ("calc_test.py", True),
        ("src/utils/date.test.ts", True),
        ("src/__tests__/x.tsx", True),
        ("app/money.spec.mjs", True),
        ("calc.py", False),
        ("src/testing_utils.ts", False),
    ],
)
def test_test_paths(path: str, is_test: bool) -> None:
    assert is_test_path(path) is is_test


def test_changed_paths_and_source_detection() -> None:
    assert changed_paths(DIFF) == ["calc.py", "tests/test_calc.py"]
    assert changes_source(DIFF)
    assert not changes_source(DOCS_DIFF)
    only_tests = "diff --git a/tests/test_a.py b/tests/test_a.py\n+++ b/tests/test_a.py\n"
    assert not changes_source(only_tests)


def test_which_tasks_get_a_logic_check() -> None:
    auto = LogicCheckSettings()
    assert check_reason(auto, "bugfix", [], DIFF) == "bugfix task"
    assert check_reason(auto, "quick_edit", [], DIFF) is None
    assert check_reason(auto, "refactor", ["payments"], DIFF) == "risk: payments"
    assert check_reason(auto, "bugfix", [], DOCS_DIFF) is None  # nothing a test can check changed
    assert check_reason(LogicCheckSettings(mode="always"), "quick_edit", [], DIFF) is not None
    assert check_reason(LogicCheckSettings(mode="off"), "bugfix", ["auth"], DIFF) is None


def test_runner_from_the_projects_checks() -> None:
    narrow = VerifyConfig(
        languages=["python"], test_narrow="pytest -q -rA --junitxml=/tmp/ca-junit.xml {target}"
    )
    r = runner_for(narrow)
    assert r is not None and r.style == "pytest"
    assert r.command("tests/test_x.py").startswith("PYTHONDONTWRITEBYTECODE=1 pytest -q -rA")
    # No pyproject.toml: the language comes from the test command.
    unit = runner_for(VerifyConfig(test=["python -m unittest discover -s tests -t . -v"]))
    assert unit is not None and (unit.language, unit.style) == ("python", "unittest")
    assert unit.command("tests/t.py").endswith("python -m unittest -v tests/t.py")
    node = runner_for(
        VerifyConfig(languages=["typescript"], test=["npx vitest run"], test_narrow="npm test -- {target}")
    )
    assert node is not None and (node.style, node.ext) == ("vitest", ".ts")
    assert not node.command("a.test.ts").startswith("PYTHONDONTWRITEBYTECODE")
    # No single-file command for a node project: no runner.
    assert runner_for(VerifyConfig(languages=["typescript"], test=["npm test"])) is None
    assert runner_for(VerifyConfig()) is None


def test_check_file_paths_never_reuse_a_project_file() -> None:
    dirs = {"tests", "src"}
    assert (
        check_file_path("tests/test_transfer.py", 1, PY, dirs, "ab12cd")
        == "tests/test_logic_check_1_ab12cd.py"
    )
    assert check_file_path("missing/test_x.py", 2, PY, dirs, "ab12cd") == "tests/test_logic_check_2_ab12cd.py"
    assert check_file_path("../../etc/test_x.py", 1, PY, set(), "t") == "test_logic_check_1_t.py"
    assert check_file_path("", 1, PY, set(), "t") == "test_logic_check_1_t.py"
    assert check_file_path("src/money.ts", 3, TS, dirs, "t") == "src/logic_check_3_t.test.ts"
    # A node project runs .ts/.js files only.
    assert check_file_path("src/money.py", 1, TS, dirs, "t") == "src/logic_check_1_t.test.ts"


@pytest.mark.parametrize(
    ("exit_code", "timed_out", "parsed", "output", "status"),
    [
        (0, False, {"passed": 2, "failed": 0, "errors": 0, "source": "pytest"}, "", "passed"),
        (0, False, {"passed": 0, "failed": 0, "errors": 0, "source": "text"}, "", "error"),  # no test ran
        (1, False, {"passed": 1, "failed": 1, "errors": 0, "source": "pytest"}, "", "failed"),
        (2, False, {"passed": 0, "failed": 0, "errors": 1, "source": "pytest"}, "ImportError", "error"),
        (1, False, {"passed": 0, "failed": 0, "errors": 1, "source": "unittest"}, "TypeError: bad", "failed"),
        (
            1,
            False,
            {"passed": 0, "failed": 0, "errors": 1, "source": "unittest"},
            "ERROR: x (unittest.loader._FailedTest.x)",
            "error",
        ),
        (1, True, {"passed": 0, "failed": 1, "errors": 0, "source": "pytest"}, "", "error"),
    ],
)
def test_classify_a_check_run(
    exit_code: int, timed_out: bool, parsed: dict, output: str, status: str
) -> None:
    assert classify_run(exit_code, timed_out, parsed, output) == status


def test_messages_carry_their_marks_and_no_code_in_the_contract() -> None:
    msg = contract_message("[fake:x] fix add", "Fix add", "", ["test: tests/test_calc.py"])
    assert msg.startswith(CONTRACT_MARK) and "fix add" in msg and "ACCEPTANCE" in msg
    hunt = hunt_message(
        "fix add", contract(), DIFF, "test passed", PY, "hypothesis", "# tests/test_calc.py\n"
    )
    assert hunt.startswith(HUNT_MARK)
    assert (
        "R1: add(a, b)" in hunt
        and "hypothesis" in hunt
        and "return a + b" in hunt
        and "PYTHONDONTWRITE" in hunt
    )


def test_feedback_names_the_requirement_the_case_and_the_output() -> None:
    case = CaseResult(
        1,
        LogicTest(requirement="R1", idea="a negative number", code="assert add(-2, 3) == 1"),
        "tests/test_logic_check_1_t.py",
        "pytest -q tests/test_logic_check_1_t.py",
        "failed",
        "E   assert 5 == 1",
    )
    text = violation_feedback(contract(), [case])
    assert "Requirement R1: add(a, b) returns a + b" in text
    assert "Case: a negative number" in text and "assert add(-2, 3) == 1" in text and "assert 5 == 1" in text
    note = summary_note(contract(), 2, ["R1: is 0 + 0 allowed?"])
    assert note.startswith("Logic check: 2 independent tests passed.")
    assert "Assumed: inputs are numbers" in note and "Open questions" in note


def _ask(fake: FakeModel, role: str, mark: str) -> str:
    messages = [
        {"role": "system", "content": "x"},
        {"role": "user", "content": f"{mark}\n\n## USER REQUEST\nhello"},
    ]
    return fake.respond(role=role, messages=messages, tools=None).text


def test_fake_model_answers_the_logic_check_with_nothing_to_test(tmp_path: Path) -> None:
    (tmp_path / "default.yaml").write_text(
        "name: default\nroles:\n  default:\n    - say: 'OK.'\n", encoding="utf-8"
    )
    fake = FakeModel(tmp_path)
    assert '"testable": false' in _ask(fake, "checker", CONTRACT_MARK)
    assert _ask(fake, "checker_deep", HUNT_MARK) == '{"tests": []}'
    assert _ask(fake, "checker", CONFIRM_MARK) == '{"judgements": []}'


def test_fake_model_uses_a_scripts_logic_check_steps(tmp_path: Path) -> None:
    (tmp_path / "s.yaml").write_text(
        "name: s\nmatch: hello\nroles:\n  checker@hunt:\n    - json: {tests: [{requirement: R1, code: 'x'}]}\n",
        encoding="utf-8",
    )
    fake = FakeModel(tmp_path)
    # checker_deep falls back to the steps scripted for checker.
    assert '"requirement": "R1"' in _ask(fake, "checker_deep", HUNT_MARK)
    assert '"testable": false' in _ask(fake, "checker", CONTRACT_MARK)


@pytest.mark.parametrize("kind", ["logic_contract", "logic_hunt", "logic_confirm"])
def test_each_logic_check_call_has_a_time_limit(kind: str) -> None:
    # Without one, a host that streams a token now and then holds the task (23 minutes in a live run).
    assert 0 < UTILITY_TIMEOUT_S[kind] <= 600
