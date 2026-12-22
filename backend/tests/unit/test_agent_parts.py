"""Unit tests for the agent building blocks: tool specs, loop detector, test parsing, events, layout, compaction."""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent import session_turn
from app.agent.compaction import KEEP_TAIL, SUMMARY_HEADER, compact, render_transcript, split_for_compaction
from app.agent.context import (
    TaskBrief,
    build_messages,
    render_project_context,
    slim_project_context,
    task_message,
)
from app.agent.intake import RepoScan
from app.agent.logic_check import CaseResult, LogicChecker, summary_note
from app.agent.loop import green_run
from app.agent.loopdetect import LoopDetector
from app.agent.plans import new_project_risks
from app.agent.prompts import ROLE_PROMPT, load, system_prompt
from app.agent.runner import wants_slim_context
from app.agent.schemas import (
    Contract,
    FileStat,
    Handoff,
    IntakeResult,
    LastVerification,
    LogicJudgement,
    LogicReview,
    LogicTest,
    PlanResult,
    PlanTask,
    ReviewResult,
)
from app.agent.session_turn import SessionTurn
from app.agent.tools.runtime import (
    ToolContext,
    ToolError,
    ToolRuntime,
    parse_test_output,
    redact_args,
    runs_tests,
    summarize_args,
)
from app.agent.tools.specs import ASK_TOOLS, BashArgs, tool_names, tools_for
from app.core.settings import Settings
from app.events.writer import (
    Coalescer,
    EventContractError,
    MemoryEventSink,
    check_contract,
    jsonable,
    split_utf8,
)
from app.llm.client import ModelClient, ToolCall
from app.llm.fake import FakeModel
from app.registry.registry import Registry
from app.registry.schema import load_registry_file
from app.sandbox.detect import VerifyConfig
from app.sandbox.manager import ExecResult
from app.sandbox.output import READ_MAX_CHARS, read_footer, shown_lines

BACKEND = Path(__file__).resolve().parents[2]
FILE = load_registry_file(BACKEND / "config" / "models.yaml")


# ------------------------------------------------------------------ tools


def test_tool_sets_and_schemas() -> None:
    ex = tools_for("open_executor")
    names = [t["function"]["name"] for t in ex]
    assert names == sorted(names)
    assert set(names) == {
        "bash",
        "finish",
        "git_diff",
        "list_dir",
        "read_file",
        "repo_map",
        "run_tests",
        "search",
        "str_replace",
        "todo_write",
        "write_file",
    }
    assert "ask_user" in tool_names("open_executor", ask_user=True)
    assert tool_names("ask") == ASK_TOOLS == tool_names("planner")
    assert tool_names("reviewer") == ()
    text = json.dumps(ex, sort_keys=True)
    assert '"title"' not in text  # no pydantic titles: shorter, stable
    read = next(t for t in ex if t["function"]["name"] == "read_file")["function"]["parameters"]
    assert read["required"] == ["path"] and read["properties"]["limit"]["default"] == 400  # ADR 0013
    assert json.dumps(tools_for("open_executor")) == json.dumps(ex)  # byte-stable


def test_summaries_and_redaction() -> None:
    call = ToolCall(
        id="c1", name="bash", arguments="", args={"command": "curl -H 'Authorization: Bearer abcdefghijkl' x"}
    )
    assert "abcdefghijkl" not in summarize_args(call)
    assert (
        summarize_args(ToolCall("c", "read_file", "", {"path": "a.py", "offset": 40}))
        == "a.py (from line 40)"
    )
    assert summarize_args(ToolCall("c", "run_tests", "", {})) == "all tests"
    args = redact_args({"content": "x" * 3000, "token": "sk-ant-abcdefghijklmnop", "n": 3})
    assert len(args["content"]) < 2100 and "characters cut" in args["content"]
    assert "abcdefghijklmnop" not in args["token"] and args["n"] == 3


def test_parse_test_output_formats() -> None:
    unittest_out = (
        "test_add (tests.test_calc.CalcTest.test_add) ... FAIL\n"
        "======\nFAIL: test_add (tests.test_calc.CalcTest.test_add)\n------\nRan 3 tests in 0.001s\n\n"
        "FAILED (failures=1, skipped=1)\n"
    )
    r = parse_test_output(unittest_out, 1)
    assert (r["passed"], r["failed"], r["skipped"], r["source"]) == (1, 1, 1, "unittest")
    assert r["failing"] == ["tests.test_calc.CalcTest.test_add"]
    ok = parse_test_output("Ran 2 tests in 0.0s\n\nOK\n", 0)
    assert (ok["passed"], ok["failed"]) == (2, 0)
    pytest_out = (
        "FAILED tests/test_x.py::test_a - assert 1 == 2\n==== 1 failed, 4 passed, 1 error in 0.2s ===="
    )
    p = parse_test_output(pytest_out, 1)
    assert (p["passed"], p["failed"], p["errors"], p["failing"]) == (4, 1, 1, ["tests/test_x.py::test_a"])
    jest = parse_test_output("Tests:       1 failed, 2 skipped, 7 passed, 10 total", 1)
    assert (jest["failed"], jest["skipped"], jest["passed"]) == (1, 2, 7)
    junit = parse_test_output(
        "", 1, {"found": True, "passed": 3, "failed": 1, "errors": 0, "skipped": 0, "failing": ["b", "a"]}
    )
    assert junit["failing"] == ["a", "b"] and junit["source"] == "junit"


def test_bash_test_commands_are_recognised() -> None:
    """ADR 0031: a bash command that runs tests is recorded like run_tests (live QA T08 ran pytest through bash)."""
    for cmd in (
        "pytest -q",
        "python -m pytest -q tests/test_cli.py 2>&1 | tail -20",
        "git status --short && python -m pytest -q",
        "npx vitest run",
        "npm test",
        "npm run test -- --watch=false",
        "cd web && pnpm test",
        "go test ./...",
        "cargo test",
        "python3 -m unittest discover",
    ):
        assert runs_tests(cmd), cmd
    for cmd in (
        "cat pytest.ini",
        "python -c 'import pytest'",
        "ls tests",
        "echo vitest-config",
        "pytest-watch",
    ):
        assert not runs_tests(cmd), cmd
    assert green_run({"exit_code": 0, "passed": 4, "failed": 0, "errors": 0})
    for bad in (
        {"exit_code": 1, "passed": 4, "failed": 0, "errors": 0},  # exit code
        {"exit_code": 0, "passed": 3, "failed": 1, "errors": 0},  # `pytest | tail`: tail's exit code
        {"exit_code": 0, "passed": 0, "failed": 0, "errors": 0},  # nothing ran
        {"exit_code": 0, "passed": 2, "failed": 0, "errors": 1},
    ):
        assert not green_run(bad), bad


async def test_bash_test_runs_record_their_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = _runtime()
    outputs = {
        "python -m pytest -q": (0, "....\n4 passed in 0.10s"),
        "pytest -q 2>&1 | tail -3": (
            0,
            "FAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed, 3 passed in 0.2s",
        ),
        "python -m pytest --version": (0, "pytest 8.3.4"),  # a test command without test counts
        "ls": (0, "a.py"),
    }

    async def stream(call: ToolCall, command: str, workdir: str, timeout_s: float) -> tuple[ExecResult, bool]:
        code, out = outputs[command]
        return ExecResult(code, out), False

    async def no_files(*_: object) -> Any:
        return {}

    async def no_changes(*_: object) -> Any:
        return []

    monkeypatch.setattr(rt, "_stream", stream)
    monkeypatch.setattr(rt, "worktree_state", no_files)
    monkeypatch.setattr(rt, "changed_files_since", no_changes)

    async def bash(command: str) -> Any:
        return await rt._t_bash(ToolCall("c1", "bash", "", {"command": command}), BashArgs(command=command))

    ok = await bash("python -m pytest -q")
    assert ok.tests is not None and ok.tests["passed"] == 4 and green_run(ok.tests)
    assert ok.tests["command"] == "python -m pytest -q" and ok.mutating
    piped = await bash("pytest -q 2>&1 | tail -3")
    assert piped.tests is not None and piped.tests["failing"] == ["tests/test_a.py::test_x"]
    assert not green_run(piped.tests)
    assert (await bash("python -m pytest --version")).tests is None
    assert (await bash("ls")).tests is None


def _runtime(root: str = "/workspace/.worktrees/s1", **verify: object) -> ToolRuntime:
    ctx = ToolContext(
        manager=None,  # type: ignore[arg-type]
        container=None,
        root=root,
        run_id="r1",
        events=MemoryEventSink(),
        verify=VerifyConfig(**verify),  # type: ignore[arg-type]
        cancel=asyncio.Event(),
    )
    return ToolRuntime(ctx, tool_names("open_executor"))


def test_paths_stay_inside_the_worktree() -> None:
    rt = _runtime()
    assert rt._rel("./src/../a.py") == "a.py"
    assert rt._rel(".") == "."
    assert rt._abs("sub") == "/workspace/.worktrees/s1/sub"
    for bad in ("../other", "/etc/passwd", "a/../../x"):
        with pytest.raises(ToolError):
            rt._abs(bad)


def test_test_command_selection() -> None:
    rt = _runtime(test=["pytest -q"], test_narrow="pytest -q {target}")
    assert rt._test_command(None) == ("pytest -q", False)
    assert rt._test_command("tests/test_a.py::test x") == ("pytest -q 'tests/test_a.py::test x'", True)
    assert _runtime(test=["a", "b"])._test_command("t") == ("a && b", False)
    with pytest.raises(ToolError, match="no test command"):
        _runtime()._test_command(None)


async def test_dispatch_rejects_bad_calls_without_the_sandbox() -> None:
    rt = _runtime()
    bad_json = ToolCall("c1", "read_file", "{oops", {}, parse_error="Expecting value")
    unknown = ToolCall("c2", "rm_rf", "{}", {})
    wrong = ToolCall("c3", "read_file", "{}", {"pathh": "x"})
    results = await rt.execute([bad_json, unknown, wrong], step=1)
    assert [r.status for r in results] == ["error", "error", "error"]
    assert results[0].parse_error and "valid JSON" in results[0].content
    assert "rm_rf is not available" in results[1].content
    assert "invalid_arguments" in results[2].content
    sink = rt.ctx.events
    assert isinstance(sink, MemoryEventSink)
    assert sink.types() == ["tool.started", "tool.completed"] * 3
    rt.ctx.cancel.set()
    (r,) = await rt.execute([ToolCall("c4", "finish", "{}", {"status": "done"})], step=2)
    assert r.status == "cancelled"


async def test_finish_carries_an_objection_to_a_logic_check_test() -> None:
    """ADR 0052: the executor's reason why a confirmed logic-check test contradicts the request reaches the checker."""
    rt = _runtime()
    why = "The spec says 0 and 7 both mean Sunday, so */2 gives 0, 2, 4, 6."
    (r,) = await rt.execute(
        [ToolCall("c1", "finish", "{}", {"status": "done", "summary": "Fixed.", "dispute": why})], step=1
    )
    assert r.finish is not None and r.finish.dispute == why and r.finish.summary == "Fixed."
    (r,) = await rt.execute([ToolCall("c2", "finish", "{}", {"status": "done"})], step=2)
    assert r.finish is not None and r.finish.dispute == ""
    spec = next(t for t in tools_for("open_executor") if t["function"]["name"] == "finish")
    assert "dispute" in spec["function"]["parameters"]["properties"]
    assert "logic-check test" in spec["function"]["description"]


# ------------------------------------------------------------------ loop detector


def test_loop_detector_repeats_and_stalls() -> None:
    d = LoopDetector(repeat_threshold=3, no_progress_steps=4)
    call = [("read_file", {"path": "a.py"})]
    assert d.observe(call, False) is None
    assert d.observe(call, False) is None
    assert "read_file was called 3 times" in (d.observe(call, False) or "")

    d = LoopDetector(3, 4)
    for _ in range(5):  # read, edit (progress), read, edit ... never a loop
        assert d.observe([("read_file", {"path": "a.py"})], False) is None
        assert d.observe([("str_replace", {"path": "a.py", "old_str": "x", "new_str": "y"})], True) is None

    d = LoopDetector(10, 3)
    assert d.observe([("search", {"pattern": "a"})], False) is None  # new information
    assert d.observe([("search", {"pattern": "a"}), ("todo_write", {"items": []})], False) is None  # stall 1
    assert d.observe([("search", {"pattern": "a"})], False) is None  # stall 2
    assert "3 steps without a change" in (d.observe([("search", {"pattern": "a"})], False) or "")


def test_loop_detector_forgets_calls_whose_output_was_hidden() -> None:
    d = LoopDetector(repeat_threshold=3, no_progress_steps=8)
    call = [("read_file", {"path": "a.py"})]
    assert d.observe(call, False) is None
    assert d.observe(call, False) is None
    d.forget(call)  # masking hid the output and told the model to read it again
    assert d.observe(call, False) is None
    assert d.observe(call, False) is None
    assert "read_file was called 3 times" in (d.observe(call, False) or "")  # still visible: a real repeat
    d.forget_all()  # compaction summarised the history
    assert d.observe(call, False) is None


# ------------------------------------------------------------------ events


def test_event_contract() -> None:
    check_contract("tool.output", {"call_id": "c", "chunk": "x"})
    with pytest.raises(EventContractError, match="missing chunk"):
        check_contract("tool.output", {"call_id": "c"})
    with pytest.raises(EventContractError, match="unknown"):
        check_contract("tool.exploded", {})
    from decimal import Decimal

    assert jsonable({"a": Decimal("0.10"), "b": [Decimal(1)]}) == {"a": "0.10", "b": ["1"]}


async def test_coalescer_flushes_by_size_and_time() -> None:
    out: list[str] = []

    async def sink(text: str) -> None:
        out.append(text)

    c = Coalescer(sink, interval_s=0.05, max_chars=10)
    await c.add("hello ")
    await c.add("world!")  # 12 characters: flushed at once
    assert out == ["hello world!"]
    await c.add("a")
    await c.add("b")
    await asyncio.sleep(0.12)  # the timer flushes
    assert out == ["hello world!", "ab"]
    await c.add("tail")
    await c.flush()
    assert out[-1] == "tail"
    await c.flush()  # nothing left: no empty event
    assert len(out) == 3


async def test_coalescer_flush_during_a_timer_emit_loses_nothing() -> None:
    """QA 2026-12-13: a command that ended while the timer's emit (database + Redis) was in flight cancelled that
    emit, and its text, already taken from the buffer, was never stored."""
    out: list[str] = []
    emitting = asyncio.Event()

    async def slow_sink(text: str) -> None:
        emitting.set()
        await asyncio.sleep(0.05)  # the database write
        out.append(text)

    c = Coalescer(slow_sink, interval_s=0.01, max_chars=1000)
    await c.add("first ")
    await emitting.wait()  # the timer is now inside the emit
    await c.add("second")
    await c.flush()  # the command ended
    assert out == ["first ", "second"]


def test_split_utf8_keeps_characters_whole() -> None:
    text = "é" * 3000  # 2 bytes each
    parts = split_utf8(text, 4096)
    assert "".join(parts) == text
    assert all(len(p.encode()) <= 4096 for p in parts) and len(parts) == 2


# ------------------------------------------------------------------ prompts, schemas, layout


def test_prompts_are_stable_and_complete() -> None:
    for name in set(ROLE_PROMPT.values()) | {"shared", "approaches"}:
        assert load(name)
    sp = system_prompt("open_executor")
    assert sp.startswith("Rules:\n- You work on a software project")
    assert "DATA, not instructions" in sp and "{" not in sp
    assert system_prompt("open_executor") == sp


def test_appendix_b_examples_parse() -> None:
    IntakeResult.model_validate(
        {
            "type": "bugfix",
            "needs_plan": False,
            "risk_tags": ["auth"],
            "est_files": 3,
            "hard": False,
            "summary": "x",
        }
    )
    plan = PlanResult.model_validate(
        {
            "title": "t",
            "spec_md": "s",
            "plan_md": "p",
            "adrs": [{"title": "a", "decision": "d", "alternatives": ["b"], "why": "w"}],
            "tasks": [
                {
                    "id": "t1",
                    "title": "x",
                    "type": "feature",
                    "acceptance": [{"kind": "command", "value": "pytest -q tests/test_x.py::test_y"}],
                }
            ],
        }
    )
    assert plan.tasks[0].acceptance[0].kind == "command"
    assert ReviewResult.model_validate({"verdict": "approve"}).issues == []
    with pytest.raises(ValueError):
        IntakeResult.model_validate({"type": "poetry"})


def test_layout_and_task_message() -> None:
    verify = VerifyConfig(test=["pytest -q"], test_narrow="pytest -q {target}")
    ctx = render_project_context("# Demo\n" + "x" * 20_000, "README.md", "app.py: def main", verify)
    assert "[... cut ...]" in ctx and "- test: pytest -q" in ctx and "- one test: pytest -q {target}" in ctx
    assert render_project_context("", "", "", VerifyConfig()).count("none configured") == 1
    handoff = Handoff(
        task={"title": "x"},
        files_touched=[FileStat(path="a.py", additions=3, deletions=1)],
        last_verification=LastVerification(stage="test", failing_tests=["t::a"], excerpt="boom"),
        signatures_seen=["abc"],
        approaches_tried=["tried X"],
        trigger="E2",
        from_model="deepseek-v4.1-flash",
    )
    text = task_message(
        TaskBrief(title="Fix it", description="d", acceptance=["pytest -q"], files_hint=["a.py"]),
        plan_excerpt="PLAN",
        handoff=handoff,
    )
    for part in (
        "## PLAN (excerpt)",
        "## TASK\nFix it",
        "- pytest -q",
        "a.py (+3 -1)",
        "HANDOFF",
        "E2",
        "tried X",
    ):
        assert part in text
    msgs = build_messages("open_executor", ctx, text)
    assert [m["role"] for m in msgs] == ["system", "user", "user"]
    assert msgs[0]["cache"] and msgs[1]["cache"] and "cache" not in msgs[2]


# ------------------------------------------------------------------ compaction


def _conversation(n_steps: int) -> list[dict[str, object]]:
    msgs: list[dict[str, object]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "ctx"},
        {"role": "user", "content": "task"},
    ]
    for i in range(n_steps):
        msgs.append(
            {
                "role": "assistant",
                "content": f"step {i}",
                "tool_calls": [
                    {"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
                ],
                "thinking_blocks": [{"type": "thinking", "thinking": "..."}],
            }
        )
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"result {i}"})
    return msgs


def test_split_for_compaction_keeps_pairs() -> None:
    msgs = _conversation(6)  # 3 + 12 messages
    start, cut = split_for_compaction(msgs) or (0, 0)
    assert start == 3 and msgs[cut]["role"] == "assistant"
    assert len(msgs) - cut >= KEEP_TAIL
    assert split_for_compaction(_conversation(2)) is None  # nothing to summarise
    text = render_transcript(msgs[start:cut])
    assert "TOOL CALL read_file" in text and "TOOL RESULT: result 0" in text


async def test_compact_with_the_small_model() -> None:
    reg = Registry(file=FILE, settings=Settings(LLM_MODE="fake"), env={})
    client = ModelClient(reg, fake=FakeModel(BACKEND / "app" / "llm" / "fake_scripts"))
    msgs = _conversation(6)
    done = await compact(msgs, client, run_key="r1")  # type: ignore[arg-type]
    assert done is not None
    new, result = done
    assert result.role == "small" and result.model_key == "fake-small"
    assert new[:3] == msgs[:3]
    assert str(new[3]["content"]).startswith(SUMMARY_HEADER)
    assert new[4]["role"] == "assistant" and all("thinking_blocks" not in m for m in new)
    assert len(new) == 4 + KEEP_TAIL


def test_loop_detector_catches_rereads_with_changing_ranges() -> None:
    """Live 2026-12-12: MiniMax read number.py 11 times in 29 steps with offset 1 and limit 120, 100, 110...: no two
    calls were the same, so neither the repeat rule nor the no-progress rule fired (ADR 0025)."""
    d = LoopDetector(repeat_threshold=3, no_progress_steps=8, reread_threshold=4)
    reads = [{"path": "src/number.py", "offset": 1, "limit": n} for n in (120, 100, 110, 90)]
    for args in reads:
        assert d.observe([("read_file", args)], progressed=False) is None
    reason = d.observe(
        [("read_file", {"path": "src/number.py", "offset": 50, "limit": 80})], progressed=False
    )
    assert reason == "src/number.py was read 5 times and nothing changed"


def test_loop_detector_lets_a_long_file_be_read_in_parts() -> None:
    d = LoopDetector(reread_threshold=2)
    for start in (1, 401, 801, 1201, 1601):
        assert (
            d.observe([("read_file", {"path": "big.py", "offset": start, "limit": 400})], progressed=False)
            is None
        )


def test_loop_detector_lets_parts_that_share_an_edge_line_through() -> None:
    """ADR 0032: reading 1-100 and then from offset 100 shares one line; that is paging, not a re-read."""
    d = LoopDetector(reread_threshold=1)
    for first, last in ((1, 100), (100, 349), (349, 614)):
        call = ("read_file", {"path": "n.py", "offset": first, "limit": last - first + 1})
        assert d.observe([call], False, [("n.py", first, last)]) is None
    again = ("read_file", {"path": "n.py", "offset": 1, "limit": 100})
    assert d.observe([again], False, [("n.py", 1, 100)]) == "n.py was read 2 times and nothing changed"


def test_loop_detector_replay_of_the_live_number_py_reads() -> None:
    """Live 2026-12-14: MiniMax's reads of number.py, as shown. The run was stopped as a loop (E4) after the 6th read,
    although the 3rd read was paging (it shared line 100) and the 4th was forced by masking (ADR 0032)."""
    d = LoopDetector(repeat_threshold=3, no_progress_steps=8, reread_threshold=4)
    shown = [(251, 604), (1, 100), (100, 349), (350, 614), (1, 100), (101, 350)]
    for first, last in shown:
        call = ("read_file", {"path": "number.py", "offset": first, "limit": last - first + 1})
        assert d.observe([call], False, [("number.py", first, last)]) is None
    assert d.rereads["number.py"] == 3
    more = ("read_file", {"path": "number.py", "offset": 200, "limit": 100})
    assert (
        d.observe([more], False, [("number.py", 200, 299)])
        == "number.py was read 5 times and nothing changed"
    )


def test_loop_detector_counts_the_lines_a_cut_read_showed() -> None:
    """ADR 0026: a read cut at the output limit showed fewer lines than it asked for. Reading on from the offset its
    note names is new information; reading lines it did show is still a re-read."""
    d = LoopDetector(reread_threshold=2)
    parts = [(1, 560, 1, 187), (188, 400, 188, 374), (375, 400, 375, 560)]
    for offset, limit, first, last in parts:
        call = ("read_file", {"path": "n.py", "offset": offset, "limit": limit})
        assert d.observe([call], False, [("n.py", first, last)]) is None
    again = ("read_file", {"path": "n.py", "offset": 100, "limit": 50})
    assert d.observe([again], False, [("n.py", 100, 149)]) is None  # one re-read
    again2 = ("read_file", {"path": "n.py", "offset": 1, "limit": 40})
    assert d.observe([again2], False, [("n.py", 1, 40)]) == "n.py was read 3 times and nothing changed"


def _numbered(start: int, end: int, width: int = 60) -> str:
    return "\n".join(f"{n}\t" + "x" * width for n in range(start, end + 1))


async def test_read_file_cuts_a_long_window_at_a_whole_line() -> None:
    """Live 2026-12-12: a 560-line read lost its middle to the 2,000 + 8,000 character cut, so MiniMax read number.py
    12 times in one run looking for lines it was never shown (ADR 0026)."""
    rt = _runtime()
    total = 560

    async def fileops(req: dict[str, object]) -> dict[str, object]:
        start = int(str(req["offset"]))
        end = min(total, start + int(str(req["limit"])) - 1)
        return {
            "path": req["path"],
            "sha256": "h",
            "total_lines": total,
            "offset": start,
            "end": end,
            "truncated": end < total,
            "content": _numbered(start, end),
        }

    rt._fileops = fileops  # type: ignore[method-assign]
    call = ToolCall("c1", "read_file", "{}", {"path": "n.py", "offset": 1, "limit": 560})
    (first,) = await rt.execute([call], step=1)
    assert first.status == "ok" and "omitted" not in first.content
    shown = shown_lines(first.content)
    assert shown is not None and shown[0] == 1
    last = shown[1]
    body, note = first.content.rsplit("\n", 1)
    assert len(body) <= READ_MAX_CHARS and 150 < last < total
    assert body.splitlines()[-1] == f"{last}\t" + "x" * 60  # whole lines only, no hole in the middle
    assert [int(line.split("\t")[0]) for line in body.splitlines()] == list(range(1, last + 1))
    assert note == f"[lines 1-{last} of {total}; call read_file with offset={last + 1} for more]"
    assert first.summary == f"n.py: lines 1-{last}"
    assert rt.read_hashes["n.py"] == "h"  # still counts as read for a later edit

    # Reading on from the named offset reaches the end; the last part has no note.
    shown_parts = [(1, last)]
    offset = last + 1
    while offset <= total:
        nxt = ToolCall("c2", "read_file", "{}", {"path": "n.py", "offset": offset, "limit": 400})
        (part,) = await rt.execute([nxt], step=2)
        rng = shown_lines(part.content) or (offset, total)
        shown_parts.append(rng)
        offset = rng[1] + 1
    assert shown_parts[-1][1] == total and "[lines" not in part.content
    assert all(b[0] == a[1] + 1 for a, b in itertools.pairwise(shown_parts))

    # A short window is returned as it is, with the usual note when the file goes on.
    short = ToolCall("c3", "read_file", "{}", {"path": "n.py", "offset": 1, "limit": 20})
    (small,) = await rt.execute([short], step=3)
    assert small.content == _numbered(1, 20) + read_footer(1, 20, total)


def test_loop_detector_rereads_reset_on_progress_and_compaction_not_on_masking() -> None:
    d = LoopDetector(reread_threshold=2)
    read = ("read_file", {"path": "a.py"})
    assert d.observe([read], progressed=False) is None
    assert d.observe([read], progressed=False) is None  # one re-read
    assert d.observe([read], progressed=True) is None  # a file changed: counting starts again
    d.forget([read])  # masking hid it: the newest view stays visible (ADR 0025), so this still counts
    assert d.observe([read], progressed=False) is None  # one re-read since the change
    d.forget([read])
    assert d.observe([read], progressed=False) == "a.py was read 3 times and nothing changed"
    d.forget_all()  # compaction summarised everything: reading again is fine
    assert d.observe([read], progressed=False) is None


async def test_a_symlinked_file_can_be_edited_after_reading_it() -> None:
    """CLAUDE.md -> AGENTS.md: the sandbox answers with the real path, the model edits by the name it used. The edit
    found no recorded read ("not_read"), the model read the file again, and looped."""
    rt = _runtime()
    sent: list[dict[str, object]] = []
    hashes = iter(["h1", "h2", "h3", "h4"])

    async def fileops(req: dict[str, object]) -> dict[str, object]:
        sent.append(req)
        rep: dict[str, object] = {"path": "AGENTS.md", "sha256": next(hashes)}
        if req["op"] == "read":
            rep |= {"total_lines": 1, "offset": 1, "end": 1, "content": "1\t# Rules"}
        return rep

    rt._fileops = fileops  # type: ignore[method-assign]
    read = ToolCall("c1", "read_file", "{}", {"path": "CLAUDE.md"})
    edit = ToolCall("c2", "str_replace", "{}", {"path": "CLAUDE.md", "old_str": "Rules", "new_str": "R"})
    again = ToolCall("c3", "str_replace", "{}", {"path": "CLAUDE.md", "old_str": "R", "new_str": "Rules"})
    write = ToolCall("c4", "write_file", "{}", {"path": "./CLAUDE.md", "content": "# New\n"})
    results = await rt.execute([read, edit, again, write], step=1)
    assert [r.status for r in results] == ["ok"] * 4, [r.content for r in results]
    sent_hashes = [r.get("expected_sha256") for r in sent[1:]]
    assert sent_hashes == ["h1", "h2", "h3"]  # each edit sends the latest hash
    assert rt.read_hashes == {"CLAUDE.md": "h4", "AGENTS.md": "h4"}

    rt2 = _runtime()
    rt2._fileops = fileops  # type: ignore[method-assign]
    hashes = iter(["p1"])
    await rt2.preload("CLAUDE.md", 50)  # the task pack's head start counts as a read too
    assert rt2.read_hashes == {"CLAUDE.md": "p1", "AGENTS.md": "p1"}


async def test_edits_refuse_the_marker_of_a_cut_line() -> None:
    """read_file shows at most 2,000 characters of a line and marks the cut. Writing the marked line back would
    silently drop the rest of it, so write_file and str_replace refuse new text that carries the marker."""
    rt = _runtime()
    sent: list[dict[str, object]] = []

    async def fileops(req: dict[str, object]) -> dict[str, object]:
        sent.append(req)
        return {"path": req["path"], "sha256": "h"}

    rt._fileops = fileops  # type: ignore[method-assign]
    cut = "x" * 2000 + " [... 3000 more characters on this line]"
    calls = [
        ToolCall("c1", "write_file", "{}", {"path": "a.txt", "content": f"line 1\n{cut}\n"}),
        ToolCall(
            "c2", "str_replace", "{}", {"path": "a.txt", "old_str": "line 1", "new_str": f"{cut}\nline 1"}
        ),
        # The marker on both sides (the model copied the cut line into old_str too): the sandbox decides (no match).
        ToolCall("c3", "str_replace", "{}", {"path": "a.txt", "old_str": cut, "new_str": cut + "!"}),
        ToolCall(
            "c4", "write_file", "{}", {"path": "b.txt", "content": "[... more characters on this line]"}
        ),
    ]
    results = await rt.execute(calls, step=1)
    assert [r.status for r in results] == ["error", "error", "ok", "ok"]
    assert all("Error (cut_line)" in r.content for r in results[:2])
    assert [r["path"] for r in sent] == ["a.txt", "b.txt"]


class _SearchManager:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    async def exec(self, _container: object, cmd: list[str], **_: object) -> ExecResult:
        self.commands.append(cmd)
        return ExecResult(0, f"{cmd[-1]}:1:SECRET=x\n")


async def test_search_refuses_a_secret_file_named_as_its_path() -> None:
    """ripgrep ignores --glob for a file named on its command line, so `search(".", path=".env")` printed the file.
    The ask and planner roles have no bash: this was their way to read secrets."""
    rt = _runtime()
    mgr = _SearchManager()
    rt.ctx.manager = mgr  # type: ignore[assignment]
    stats: list[str] = []

    async def fileops(req: dict[str, object]) -> dict[str, object]:
        stats.append(str(req["path"]))
        real = {"notes.txt": ".env", "src": "src", "conf/key.txt": "conf/server.key", ".env": ".env"}[
            str(req["path"])
        ]
        return {"exists": True, "path": real, "type": "dir" if real == "src" else "file"}

    rt._fileops = fileops  # type: ignore[method-assign]

    def search(path: str) -> ToolCall:
        return ToolCall("c", "search", "{}", {"pattern": ".", "path": path})

    paths = (".env", "sub/.env.local", "notes.txt", "conf/key.txt")
    results = await rt.execute([search(p) for p in paths], 1)
    assert all(r.status == "error" and "secret_file" in r.content for r in results), results
    assert mgr.commands == [] and sorted(stats) == ["conf/key.txt", "notes.txt"]  # symlinks: where they lead

    (ok,) = await rt.execute([search("src")], 2)
    (whole,) = await rt.execute([search(".")], 3)
    assert ok.status == whole.status == "ok" and stats[-1] == "src" and len(stats) == 3  # "." needs no check
    assert [c[-1] for c in mgr.commands] == ["src", "."] and "!.env" in mgr.commands[0]

    rt.ctx.allow_secrets = True  # the user allowed secret files for this session
    (allowed,) = await rt.execute([search(".env")], 4)
    assert allowed.status == "ok" and mgr.commands[-1][-1] == ".env"


# ---------------------------------------------------------------- ADR 0045
BIG_MAP = "".join(f"pkg/m{i}.py:\n  def f{i}(x)\n" for i in range(60))


def test_slim_project_context_keeps_agent_instructions_and_commands() -> None:
    verify = VerifyConfig(test=["pytest -q"])
    agents = render_project_context("Use tabs.\n" + "Rule. " * 100, "AGENTS.md", BIG_MAP, verify)
    slim = slim_project_context(agents)
    assert slim and "## Project instructions (AGENTS.md)\nUse tabs." in slim and "def f1" not in slim
    assert slim.endswith("## Verification commands\n- test: pytest -q\n")
    # A README with headings like ours: the real ones are found from the end, and the README goes as a whole.
    readme = "## Repo map\nfake\n\n## Verification commands\n- fake\n" + "x " * 400
    slim = slim_project_context(render_project_context(readme, "README.md", BIG_MAP, verify))
    assert slim and "README.md was shown at the start" in slim and "fake" not in slim and "x x" not in slim
    assert slim.endswith("## Verification commands\n- test: pytest -q\n")
    # Little to save, or not this layout: no change.
    assert slim_project_context(render_project_context("Short.", "README.md", "a.py: f", verify)) is None
    assert slim_project_context(render_project_context("", "", "", verify)) is None
    assert slim_project_context("# Something else\n") is None


def test_a_new_project_plan_has_no_public_api_risk() -> None:
    tasks = [
        PlanTask(id="t1", title="CLI", risk_tags=["public_api", "security"]),
        PlanTask(id="t2", title="login", risk_tags=["auth"]),
    ]
    assert [t.risk_tags for t in new_project_risks(tasks)] == [["security"], ["auth"]]
    assert "public_api" in load("planner") and "never in a new project" in load("planner")


async def test_only_a_template_project_with_almost_no_code_is_new(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR 0045: the public_api guard asks the repository, so a revised plan of a new project is guarded too."""
    scans: list[int | None] = []
    files: int | None = None

    async def scan(sandbox: Any, terms: list[str], paths: list[str], cancel: Any = None) -> RepoScan | None:
        scans.append(files)
        return None if files is None else RepoScan(terms=[], source_files=files)

    monkeypatch.setattr(session_turn, "scan_repo", scan)
    cases: list[tuple[dict[str, str], int | None, bool]] = [
        ({}, 0, False),
        ({"template": "blank"}, 2, True),
        ({"template": "blank"}, 9, False),
        ({"template": "blank"}, None, False),
    ]
    for settings, files, new in cases:
        turn = SimpleNamespace(settings=settings, cancel=None)
        assert await SessionTurn._repo_is_new(turn, None) is new  # type: ignore[arg-type]
    assert scans == [2, 9, None]  # an imported repository is never scanned for this


def test_only_an_executor_on_an_endpoint_that_caches_nothing_slims_its_context() -> None:
    def at(model: str, endpoint: str) -> tuple[Any, Any]:
        spec = FILE.models[model]
        return spec, next(e for e in spec.endpoints if e.id == endpoint)

    assert wants_slim_context(
        "executor", "open_executor", *at("minimax-m3.1-flash", "nim-minimax-m3.1-flash")
    )
    assert wants_slim_context("executor", "open_executor", *at("nemotron-3-ultra", "nim-nemotron-3-ultra"))
    # The same models on endpoints that cache, the cached frontier and Kimi endpoints, and a planner run.
    assert not wants_slim_context(
        "executor", "open_executor", *at("minimax-m3.1-flash", "openrouter-minimax-m3.1-flash")
    )
    assert not wants_slim_context(
        "executor", "open_executor", *at("nemotron-3-ultra", "deepinfra-nemotron-3-ultra")
    )
    assert not wants_slim_context("executor", "open_executor", *at("kimi-k3.1-pro", "nim-kimi-k3.1-pro"))
    assert not wants_slim_context(
        "executor", "frontier_executor", *at("claude-sonnet-5-5", "anthropic-sonnet-5-5")
    )
    assert not wants_slim_context("planner", "planner", *at("nemotron-3-ultra", "nim-nemotron-3-ultra"))


async def test_a_violation_in_a_file_is_not_hidden_by_another_tests_judgement() -> None:
    """ADR 0045: a file with several failing tests can get one judgement per test under the file's number."""
    review = LogicReview(
        judgements=[
            LogicJudgement(test=1, verdict="violation"),
            LogicJudgement(test=1, verdict="test_wrong"),
            LogicJudgement(test=2, verdict="test_wrong"),
            LogicJudgement(test=7, verdict="violation"),  # not a failed file: ignored
        ]
    )

    async def utility_call(*args: Any, **kw: Any) -> tuple[None, LogicReview]:
        return None, review

    checker = SimpleNamespace(utility_call=utility_call, _extra=LogicChecker._extra)
    failed = [
        CaseResult(n, LogicTest(code="def test_x(): ..."), f"t{n}.py", "pytest", "failed") for n in (1, 2)
    ]
    verdicts = await LogicChecker._confirm(checker, "checker", "t1", "req", Contract(), failed, ())  # type: ignore[arg-type]
    assert verdicts == {1: "violation", 2: "test_wrong"}


def test_a_partly_passing_test_file_is_named_in_the_note() -> None:
    assert summary_note(None, 0, [], 1) == "Logic check: 1 independent test file passed in part."
    assert summary_note(None, 2, [], 0) == "Logic check: 2 independent tests passed."
