"""Unit tests for the agent building blocks: tool specs, loop detector, test parsing, events, layout, compaction."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.agent.compaction import KEEP_TAIL, SUMMARY_HEADER, compact, render_transcript, split_for_compaction
from app.agent.context import TaskBrief, build_messages, render_project_context, task_message
from app.agent.loopdetect import LoopDetector
from app.agent.prompts import ROLE_PROMPT, load, system_prompt
from app.agent.schemas import FileStat, Handoff, IntakeResult, LastVerification, PlanResult, ReviewResult
from app.agent.tools.runtime import (
    ToolContext,
    ToolError,
    ToolRuntime,
    parse_test_output,
    redact_args,
    summarize_args,
)
from app.agent.tools.specs import ASK_TOOLS, tool_names, tools_for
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
