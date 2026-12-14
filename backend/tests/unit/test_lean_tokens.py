"""Token and frontier cost reductions (ADR 0013): masking, the rolling cache breakpoint, the task pack, the cheaper
steps before a frontier run, per-run token budgets, the advisor and the smaller role defaults."""

from __future__ import annotations

import dataclasses
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.compaction import (
    MASK_FILE_KEEP_CHARS,
    MASK_MARK,
    covered_lines,
    mask_old_results,
    pinned_file_views,
)
from app.agent.context import (
    MAX_README_CHARS,
    PREFIX_PARTS,
    TaskBrief,
    build_messages,
    render_project_context,
    task_message,
    with_rolling_cache,
)
from app.agent.escalation import MAX_RESTARTS, Action, TaskHistory, cheaper_first
from app.agent.loop import OutcomeKind, executor_loop
from app.agent.orchestrator import family
from app.agent.schemas import AdvisorAdvice
from app.agent.taskpack import MAX_FILES, PACK_HEADER, build_task_pack, code_terms, rank_matches
from app.agent.tools.runtime import ToolError
from app.agent.tools.specs import tool_names, tools_for
from app.llm.client import LlmRequest, prepare_messages
from app.registry.schema import Budget, cache_mode
from app.router.engine import TaskFeatures, get_router
from app.sandbox.detect import VerifyConfig
from tests.unit.test_executor_loop import StubRuntime, make, write_script
from tests.unit.test_llm_client import MESSAGES, client_for

LONG = "x" * 600


def conversation(results: list[str], *, pack: str | None = None) -> list[dict[str, Any]]:
    """Parts 1-3, an optional task pack, then one assistant tool call and its result per entry."""
    messages = build_messages("open_executor", "# Project context\n", "## TASK\ndo it")
    if pack is not None:
        messages.append({"role": "user", "content": pack})
    for i, content in enumerate(results):
        call = {
            "id": f"c{i}",
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": f"f{i}.py"})},
        }
        messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": content})
    return messages


def tool_contents(messages: list[dict[str, Any]]) -> list[str]:
    return [m["content"] for m in messages if m.get("role") == "tool"]


# ---------------------------------------------------------------- C4: observation masking


def test_mask_hides_old_long_results_and_keeps_the_newest() -> None:
    messages = conversation([LONG, "short", LONG, LONG, LONG, LONG])
    assert mask_old_results(messages, keep=3) == 2  # f0 and f2; "short" (f1) costs little and stays
    contents = tool_contents(messages)
    assert contents[0].startswith(MASK_MARK) and "read_file(path=f0.py)" in contents[0]
    assert "Run the tool again" in contents[0] and "1 lines" in contents[0]
    assert contents[1] == "short" and contents[2].startswith(MASK_MARK)
    assert contents[3:] == [LONG, LONG, LONG]
    assert mask_old_results(messages, keep=3) == 0  # already hidden: nothing to do, the prefix stays stable
    # Parts 1-3 are never touched.
    assert all(not str(m.get("content", "")).startswith(MASK_MARK) for m in messages[:PREFIX_PARTS])


def test_mask_never_hides_results_the_model_has_not_seen() -> None:
    """One step that reads five files: all five stay until the model has had a turn with them (live eval T02)."""
    messages = build_messages("open_executor", "# Project context\n", "## TASK\ndo it")
    calls = [
        {
            "id": f"c{i}",
            "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": f"f{i}.py"})},
        }
        for i in range(5)
    ]
    messages.append({"role": "assistant", "content": "", "tool_calls": calls})
    messages += [{"role": "tool", "tool_call_id": f"c{i}", "content": LONG} for i in range(5)]
    assert mask_old_results(messages, keep=3) == 0
    assert tool_contents(messages) == [LONG] * 5
    # After the model's next turn they are old: the newest three stay, the rest are hidden as before.
    messages.append({"role": "assistant", "content": "", "tool_calls": [{**calls[0], "id": "c5"}]})
    messages.append({"role": "tool", "tool_call_id": "c5", "content": LONG})
    assert mask_old_results(messages, keep=3) == 3
    assert [c.startswith(MASK_MARK) for c in tool_contents(messages)] == [
        True,
        True,
        True,
        False,
        False,
        False,
    ]


def test_mask_waits_for_a_batch_on_caching_endpoints() -> None:
    messages = conversation([LONG] * 6)
    assert mask_old_results(messages, keep=3, min_batch=4) == 0  # 3 waiting: the cache is worth more
    assert tool_contents(messages)[0] == LONG
    messages = conversation([LONG] * 7)
    assert mask_old_results(messages, keep=3, min_batch=4) == 4


def test_mask_hides_the_task_pack_once_the_run_moved_on() -> None:
    pack = (
        f"{PACK_HEADER}\n\n### app/a.py (12 lines)\n    1\tx = 1\n"
        + "y" * 600
        + "\n\n### b.py (3 lines)\n    1\tz"
    )
    messages = conversation([LONG, LONG], pack=pack)
    assert mask_old_results(messages, keep=3) == 0  # only two tool results after it
    messages = conversation([LONG, LONG, LONG], pack=pack)
    assert mask_old_results(messages, keep=3) == 1
    stub = messages[PREFIX_PARTS]["content"]
    assert (
        stub.startswith(MASK_MARK) and "app/a.py, b.py" in stub and messages[PREFIX_PARTS]["role"] == "user"
    )


# ---------------------------------------------------------------- F1: rolling cache breakpoint


def test_rolling_cache_marks_the_newest_text_message_only_in_the_copy() -> None:
    messages = conversation(["out 1", "out 2"])
    sent = with_rolling_cache(messages)
    assert sent[-1]["cache"] is True and "cache" not in messages[-1]  # state.messages is not changed
    assert (
        sum(1 for m in sent if m.get("cache")) == 3
    )  # system, project context, newest: within Anthropic's 4
    # An assistant message with only tool calls has no text: the marker goes to the message before it.
    messages.append({"role": "assistant", "content": "", "tool_calls": []})
    assert with_rolling_cache(messages)[-2].get("cache") is True
    # Only parts 1-3: they carry their own breakpoints, nothing is added.
    base = build_messages("open_executor", "ctx", "task")
    assert [bool(m.get("cache")) for m in with_rolling_cache(base)] == [True, True, True]


def test_rolling_cache_becomes_cache_control_only_for_explicit_caching() -> None:
    sent = with_rolling_cache(conversation(["out 1"]))
    explicit = prepare_messages(sent, explicit_cache=True)
    assert explicit[-1]["content"] == [
        {"type": "text", "text": "out 1", "cache_control": {"type": "ephemeral"}}
    ]
    assert explicit[-1]["role"] == "tool" and explicit[-1]["tool_call_id"] == "c0"
    auto = prepare_messages(sent, explicit_cache=False)
    assert auto[-1]["content"] == "out 1" and all("cache" not in m for m in auto)


def test_cache_mode_endpoint_override() -> None:
    client, _h, _ = client_for({"NVIDIA_API_KEY": "x"})
    model = client.registry.file.models["minimax-m3.1-flash"]
    nim = next(e for e in model.endpoints if e.id == "nim-minimax-m3.1-flash")
    assert cache_mode(model, nim) == "none"  # measured: 0 cached tokens on NIM, so masking does not wait
    claude = client.registry.file.models["claude-sonnet-5-5"]
    assert cache_mode(claude, claude.endpoints[0]) == "explicit"


# ---------------------------------------------------------------- C1: task pack


def test_code_terms_find_paths_and_identifiers() -> None:
    paths, terms = code_terms(
        "Fix `parse_config()` in app/config.py so that loadSettings and `Router.route` handle a missing "
        "routing.yaml; see validate_budget(x)."
    )
    assert paths == ["app/config.py", "routing.yaml"]
    assert terms[:4] == ["parse_config", "route", "validate_budget", "loadSettings"]
    assert "config" not in terms  # the file names are already in paths
    assert code_terms("Make the page look nicer") == ([], [])


def test_rank_matches_orders_by_count() -> None:
    out = "./b.py:2\n./a.py:7\nnot a match\nc/d.ts:2\n"
    assert rank_matches(out) == ["a.py", "b.py", "c/d.ts"]


class PackRuntime:
    """Just enough of ToolRuntime for build_task_pack: preload and ctx.manager.exec (ripgrep)."""

    def __init__(self, files: dict[str, str], rg: str = "") -> None:
        self.files, self.rg_out = files, rg
        self.read: list[str] = []
        self.commands: list[list[str]] = []
        manager = SimpleNamespace(exec=self._exec)
        self.ctx = SimpleNamespace(manager=manager, container="c", root="/w", allow_secrets=False)

    async def _exec(self, container: str, cmd: list[str], **kw: Any) -> SimpleNamespace:
        self.commands.append(cmd)
        return SimpleNamespace(exit_code=0 if self.rg_out else 1, stdout=self.rg_out)

    async def preload(self, path: str, limit: int) -> dict[str, Any]:
        if path not in self.files:
            raise ToolError("not_found", f"{path} not found")
        self.read.append(path)
        lines = self.files[path].splitlines()
        shown = "\n".join(f"{i:>5}\t{x}" for i, x in enumerate(lines[:limit], 1))
        return {"path": path, "content": shown, "total_lines": len(lines), "end": min(limit, len(lines))}


async def test_task_pack_uses_hints_then_the_locator() -> None:
    rt = PackRuntime(
        {"a.py": "def parse_config():\n    pass\n", "b.py": "x = 1\n", "c.py": "\n" * 400 + "z\n"}
    )
    pack = await build_task_pack(rt, TaskBrief("t", files_hint=["a.py", "b.py"]))  # type: ignore[arg-type]
    assert pack.startswith(PACK_HEADER) and "### a.py (2 lines)" in pack and "### b.py (1 lines)" in pack
    assert rt.commands == []  # two hinted files: no search
    rt = PackRuntime(
        {"a.py": "def parse_config(): ...\n", "c.py": "\n" * 400 + "z\n"}, rg="./c.py:1\n./a.py:3\n"
    )
    pack = await build_task_pack(rt, TaskBrief("Fix parse_config", description="It fails"))  # type: ignore[arg-type]
    assert rt.read == ["a.py", "c.py"] and "lines 1-250 of 401; read_file(offset=251)" in pack
    cmd = rt.commands[0]
    assert cmd[:4] == ["rg", "--count-matches", "--word-regexp", "--fixed-strings"] and "parse_config" in cmd
    assert "!.env" in cmd or any(g.startswith("!") and "env" in g for g in cmd)  # secrets are not searched


async def test_task_pack_is_empty_when_nothing_matches_and_never_raises() -> None:
    rt = PackRuntime({})
    assert await build_task_pack(rt, TaskBrief("Make it nicer")) == ""  # type: ignore[arg-type]
    assert await build_task_pack(rt, TaskBrief("x", files_hint=["gone.py"])) == ""  # type: ignore[arg-type]
    many = {f"f{i}.py": "a\n" for i in range(8)}
    rt = PackRuntime(many)
    pack = await build_task_pack(rt, TaskBrief("x", files_hint=list(many)))  # type: ignore[arg-type]
    assert pack.count("\n### ") == MAX_FILES


# ---------------------------------------------------------------- L1, L2, M1: smaller defaults


def test_todo_tool_only_for_bigger_tasks_and_smaller_read_defaults() -> None:
    assert "todo_write" in tool_names("open_executor")
    assert "todo_write" not in tool_names("open_executor", todo=False)
    assert "todo_write" not in [t["function"]["name"] for t in tools_for("open_executor", todo=False)]
    tools = {t["function"]["name"]: t["function"]["parameters"] for t in tools_for("open_executor")}
    assert tools["read_file"]["properties"]["limit"]["default"] == 400
    assert tools["search"]["properties"]["max_results"]["default"] == 50
    assert tool_names("planner_deep") == tool_names("planner")


def test_readme_is_capped_harder_than_agent_instructions() -> None:
    long = "# Demo\n" + "x" * 20_000
    readme = render_project_context(long, "README.md", "", VerifyConfig())
    agents = render_project_context(long, "AGENTS.md", "", VerifyConfig())
    assert MAX_README_CHARS < len(readme) < MAX_README_CHARS + 600
    assert len(agents) > len(readme) + 8_000


# ---------------------------------------------------------------- routing: advisor mode, planner budget


def test_planner_budget_and_token_budgets() -> None:
    router = get_router()
    planner = router.budget_for("planner")
    assert planner == router.budget_for("planner_deep") == router.defaults.planner_budget
    assert planner is not None and planner.max_input_tokens == 120_000
    assert router.budget_for("open_executor").max_input_tokens == 240_000
    assert router.budget_for("frontier_executor").max_input_tokens == 150_000
    assert router.budget_for("advisor") == router.budget_for("frontier_executor")
    assert router.budget_for("reviewer_lite") == router.budget_for("small")


def test_risky_work_still_starts_on_the_frontier_executor() -> None:
    d = get_router().route(TaskFeatures(type="bugfix", risk_tags=["auth"]))
    assert (d.rule_id, d.role, d.mode) == ("R2-risky", "frontier_executor", "execute")


# ---------------------------------------------------------------- F5 and M4: cheaper steps first


def test_cheaper_first_restarts_once_then_advises_once_then_escalates() -> None:
    h = TaskHistory()
    stuck = Action("escalate", "E4", "frontier_executor", "no progress")
    a = cheaper_first(stuck, "open_executor", h, advisor=True)
    assert (a.kind, a.trigger, a.role) == ("restart", "E4", "open_executor") and "fresh restart" in a.reason
    h.restarts = MAX_RESTARTS
    a = cheaper_first(stuck, "open_executor", h, advisor=True)
    assert (a.kind, a.role) == ("advise", "open_executor") and "advisor" in a.reason
    h.advised = True
    assert cheaper_first(stuck, "open_executor", h, advisor=True) is stuck
    # Repeated failures (E2) skip the restart: the same model would fail the same way.
    failing = Action("escalate", "E2", "frontier_executor", "checks keep failing")
    assert cheaper_first(failing, "small_executor", TaskHistory(), advisor=True).kind == "advise"
    assert cheaper_first(failing, "open_executor", TaskHistory(), advisor=False) is failing
    # Frontier roles, switches, replans and stops are unchanged.
    assert cheaper_first(stuck, "frontier_executor", TaskHistory(), advisor=True) is stuck
    for other in (Action("switch", "E7", "open_executor", ""), Action("replan", "E3", "planner", "")):
        assert cheaper_first(other, "open_executor", TaskHistory(), advisor=True) is other


def test_family_from_the_registry_key() -> None:
    assert family("minimax-m3.1-flash") == family("minimax-m3") == "minimax"
    assert family("kimi-k3.1-pro") != family("glm-5.3")


def test_advice_renders_into_the_task_message() -> None:
    advice = AdvisorAdvice(
        diagnosis="The parser drops the last line.",
        steps=["In app/parse.py, keep the tail in split_lines()", "Add a test"],
        code_hints="return text.split('\\n')",
        risks=["Windows line endings"],
    )
    text = advice.render()
    assert (
        text.startswith("Diagnosis: The parser") and "1. In app/parse.py" in text and "2. Add a test" in text
    )
    assert "Code hints:\nreturn" in text and "Watch out for:\n- Windows line endings" in text
    assert "Code hints" not in AdvisorAdvice(diagnosis="d", steps=["s"]).render()
    with pytest.raises(ValueError):
        AdvisorAdvice(diagnosis="d", steps=[])
    msg = task_message(TaskBrief("Fix the parser", advice=text))
    assert "## ADVICE from the advisor" in msg and "1. In app/parse.py" in msg
    assert "ADVICE" not in task_message(TaskBrief("Fix the parser"))


# ---------------------------------------------------------------- M3: token budget per run, thinking off


async def test_run_token_budget_stops_free_endpoints(tmp_path: Path) -> None:
    steps = "".join(f"    - tools: [{{name: read_file, args: {{path: f{i}.py}}}}]\n" for i in range(10))
    fake = write_script(tmp_path, "explore", steps)
    budget = Budget(max_steps=30, max_attempts=1, max_usd=Decimal("5"), max_input_tokens=1)
    state, deps, *_ = make(fake, "explore", budget=budget)
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.BUDGET and "token budget of 1 input tokens" in (out.reason or "")
    assert state.steps == 1 and state.input_tokens > 0


async def test_old_results_are_masked_during_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.agent.loop.MASK_FILE_KEEP_CHARS", 0)  # the keep-N rule alone (no file views)
    steps = "".join(f"    - tools: [{{name: read_file, args: {{path: f{i}.py}}}}]\n" for i in range(6))
    steps += "    - tools: [{name: finish, args: {status: done, summary: ok}}]\n"
    fake = write_script(tmp_path, "masked", steps)
    state, deps, *_ = make(fake, "masked")
    state.caches = False  # an endpoint without a prompt cache: hide at once
    deps = dataclasses.replace(deps, runtime=LongRuntime())  # type: ignore[arg-type]
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED
    contents = tool_contents(state.messages)
    hidden = [c for c in contents if c.startswith(MASK_MARK)]
    # Masking runs before each request: the 6 read_file results are in by the last request, 3 of them older than
    # the newest 3. The finish result comes after the last request.
    assert len(contents) == 7 and len(hidden) == 3
    assert all("read_file(path=f" in c for c in hidden)


async def test_rereading_a_hidden_result_is_not_a_loop(tmp_path: Path) -> None:
    """Live eval T04: a.py was read, hidden after three newer reads, and read again as the stub says. The third read
    stopped the run as a loop although every earlier output of it was hidden."""
    paths = ["a", "b", "c", "d", "a", "e", "f", "g", "a"]
    steps = "".join(f"    - tools: [{{name: read_file, args: {{path: {p}.py}}}}]\n" for p in paths)
    steps += "    - tools: [{name: finish, args: {status: done, summary: ok}}]\n"
    fake = write_script(tmp_path, "reread", steps)
    state, deps, *_ = make(fake, "reread")
    state.caches = False
    deps = dataclasses.replace(deps, runtime=LongRuntime())  # type: ignore[arg-type]
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED


async def test_rereading_a_visible_result_is_still_a_loop(tmp_path: Path) -> None:
    steps = "    - tools: [{name: read_file, args: {path: a.py}}]\n" * 3
    steps += "    - tools: [{name: finish, args: {status: done, summary: ok}}]\n"
    fake = write_script(tmp_path, "visible", steps)
    state, deps, *_ = make(fake, "visible")
    state.caches = False
    deps = dataclasses.replace(deps, runtime=LongRuntime())  # type: ignore[arg-type]
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.LOOP


class LongRuntime(StubRuntime):
    async def execute(self, calls: list[Any], step: int) -> list[Any]:
        out = await super().execute(calls, step)
        for r in out:
            r.content = f"{r.name} output\n" + "line\n" * 200
        return out


def test_thinking_off_sends_the_endpoint_params_only_when_set() -> None:
    client, _h, _ = client_for({"NVIDIA_API_KEY": "x"})
    reg = client.registry
    sel = reg.select("intake", None, health={})
    req = LlmRequest(role="intake", messages=MESSAGES, pin_model=sel.model_key)
    plain = client.request_kwargs(sel, req)
    ep = sel.endpoint.model_copy(
        update={"no_thinking_params": {"extra_body": {"thinking": {"type": "disabled"}}}}
    )
    off = client.request_kwargs(dataclasses.replace(sel, endpoint=ep), req)
    assert off["extra_body"]["thinking"] == {"type": "disabled"}
    assert "thinking" not in plain.get("extra_body", {})
    # The endpoint's own extra_body stays (Nemotron switches thinking off through chat_template_kwargs).
    assert {k: v for k, v in off["extra_body"].items() if k != "thinking"} == plain.get("extra_body", {})
    # A role without `thinking: false` does not get the params.
    planner = LlmRequest(role="planner", messages=MESSAGES, pin_model=sel.model_key)
    assert "thinking" not in client.request_kwargs(dataclasses.replace(sel, endpoint=ep), planner).get(
        "extra_body", {}
    )


# ---------------------------------------------------------------- ADR 0025: the newest file views stay whole
def steps(*calls: tuple[str, dict[str, Any], str]) -> list[dict[str, Any]]:
    """Parts 1-3, then one assistant step per (tool, args, result)."""
    messages = build_messages("open_executor", "# Project context\n", "## TASK\ndo it")
    for i, (name, args, content) in enumerate(calls):
        call = {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": content})
    messages.append({"role": "assistant", "content": "next"})
    return messages


def test_mask_keeps_the_newest_view_of_each_file() -> None:
    def calls() -> list[dict[str, Any]]:
        return steps(
            ("read_file", {"path": "number.py"}, "N" * 600),
            ("read_file", {"path": "init.py"}, "I" * 600),
            ("search", {"pattern": "x"}, LONG),
            ("search", {"pattern": "y"}, LONG),
            ("search", {"pattern": "z"}, LONG),
        )

    plain = calls()
    assert (
        mask_old_results(plain, keep=3) == 2
    )  # before ADR 0025: both files gone, so the model read them again
    pinned = calls()
    assert mask_old_results(pinned, keep=3, file_budget=24_000) == 0
    assert tool_contents(pinned)[:2] == ["N" * 600, "I" * 600]


def test_mask_hides_a_view_that_a_newer_read_of_the_same_lines_replaces() -> None:
    messages = steps(
        ("read_file", {"path": "number.py", "offset": 1, "limit": 120}, "old" + "N" * 600),
        ("read_file", {"path": "number.py", "offset": 390, "limit": 100}, "tail" + "N" * 600),
        ("read_file", {"path": "number.py", "offset": 1, "limit": 130}, "new" + "N" * 600),
        ("search", {"pattern": "x"}, LONG),
        ("search", {"pattern": "y"}, LONG),
        ("search", {"pattern": "z"}, LONG),
    )
    assert mask_old_results(messages, keep=3, file_budget=24_000) == 1
    first, tail, newest = tool_contents(messages)[:3]
    assert first.startswith(MASK_MARK) and tail.startswith("tail") and newest.startswith("new")


def test_mask_keeps_an_older_view_that_newer_reads_cover_only_in_part() -> None:
    """Live 2026-12-14 (ADR 0032): MiniMax read number.py 251-604, then 1-100 and 100-349. The newer 100-349 overlapped
    the old view, which was hidden whole, lines 350-604 too, so the model had to read 350-614 again."""
    messages = steps(
        ("read_file", {"path": "number.py", "offset": 251, "limit": 354}, "old" + "N" * 600),
        ("read_file", {"path": "number.py", "offset": 1, "limit": 100}, "head" + "N" * 600),
        ("read_file", {"path": "number.py", "offset": 100, "limit": 250}, "mid" + "N" * 600),
        ("search", {"pattern": "x"}, LONG),
        ("search", {"pattern": "y"}, LONG),
        ("search", {"pattern": "z"}, LONG),
    )
    assert mask_old_results(messages, keep=3, file_budget=24_000) == 0
    assert [c[:4] for c in tool_contents(messages)[:3]] == ["oldN", "head", "midN"]


def test_a_source_file_and_its_tests_fit_the_file_budget() -> None:
    """Live 2026-12-14 (ADR 0032): number.py in three parts, test_number.py and __init__.py, at the sizes the model
    was sent. Under the old 24,000-character budget the test file was hidden and read again."""

    def calls() -> list[dict[str, Any]]:
        return steps(
            ("read_file", {"path": "tests/test_number.py"}, "T" * 12_053),
            ("read_file", {"path": "src/humanize/__init__.py"}, "I" * 1_245),
            ("read_file", {"path": "src/humanize/number.py", "offset": 1, "limit": 100}, "a" * 2_852),
            ("read_file", {"path": "src/humanize/number.py", "offset": 101, "limit": 250}, "b" * 8_350),
            ("read_file", {"path": "src/humanize/number.py", "offset": 351, "limit": 270}, "c" * 8_878),
            ("search", {"pattern": "x"}, LONG),
            ("search", {"pattern": "y"}, LONG),
            ("search", {"pattern": "z"}, LONG),
        )

    assert mask_old_results(calls(), keep=3, file_budget=24_000) >= 1
    kept = calls()
    assert mask_old_results(kept, keep=3, file_budget=MASK_FILE_KEEP_CHARS) == 0
    assert not any(c.startswith(MASK_MARK) for c in tool_contents(kept))


def test_covered_lines_counts_each_line_once() -> None:
    assert covered_lines(1, 100, []) == 0
    assert covered_lines(100, 349, [(1, 100), (251, 604)]) == 100  # line 100 and lines 251-349
    assert covered_lines(1, 120, [(1, 100), (50, 130)]) == 120
    assert covered_lines(10, 20, [(1, 5), (30, 40)]) == 0


def test_mask_does_not_keep_a_view_of_a_file_edited_after_it() -> None:
    messages = steps(
        ("read_file", {"path": "number.py"}, "N" * 600),
        ("str_replace", {"path": "number.py", "old_str": "a", "new_str": "b"}, "ok"),
        ("search", {"pattern": "x"}, LONG),
        ("search", {"pattern": "y"}, LONG),
        ("search", {"pattern": "z"}, LONG),
    )
    mask_old_results(messages, keep=3, file_budget=24_000)
    assert tool_contents(messages)[0].startswith(MASK_MARK)  # it no longer shows the file


def test_pinned_file_views_stay_within_the_budget() -> None:
    messages = steps(*[("read_file", {"path": f"f{i}.py"}, "x" * 1000) for i in range(6)])
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    pinned = pinned_file_views(messages, tool_idx, budget=2500)
    assert pinned == set(tool_idx[-2:])  # the two newest views fit, newest first


def test_parts_of_a_read_cut_at_the_output_limit_both_stay_pinned() -> None:
    """ADR 0026: a read that asked for lines 1-560 but showed 1-187 does not overlap the next part (188-374), so the
    newer part does not push the older one out."""
    first = "N" * 600 + "\n[lines 1-187 of 560; call read_file with offset=188 for more]"
    second = "M" * 600 + "\n[lines 188-374 of 560; call read_file with offset=375 for more]"
    messages = steps(
        ("read_file", {"path": "number.py", "offset": 1, "limit": 560}, first),
        ("read_file", {"path": "number.py", "offset": 188, "limit": 400}, second),
        ("search", {"pattern": "x"}, LONG),
        ("search", {"pattern": "y"}, LONG),
        ("search", {"pattern": "z"}, LONG),
    )
    assert mask_old_results(messages, keep=3, file_budget=24_000) == 0
    assert tool_contents(messages)[:2] == [first, second]
