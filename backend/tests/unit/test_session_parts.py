"""M5 parts without a database: slash commands, titles, JSON extraction, history, transcript reducer, ask runs."""

from __future__ import annotations

from pathlib import Path

from app.agent.loop import OutcomeKind, executor_loop
from app.agent.session_turn import extract_json, render_history
from app.agent.slash import parse, title_from
from app.agent.tools.specs import tools_for
from app.api.sessions import sse_format
from app.db.models import Message
from app.events.transcript import TOOL_OUTPUT_CHARS, reduce_events
from tests.unit.test_executor_loop import make, write_script


def test_slash_modes_commands_and_mentions() -> None:
    p = parse("/ask what does @src/app.py do? see @README.md.")
    assert p.mode == "ask" and p.command is None
    assert p.text == "what does @src/app.py do? see @README.md."
    assert p.mentions == ["src/app.py", "README.md"]
    assert parse("/PLAN add login").mode == "plan"
    assert parse("/review").command == "review" and parse("/review").text == ""
    assert parse("email me at a@b.com").mentions == []  # not a mention
    plain = parse("  fix the /ask handler ")
    assert plain.mode is None and plain.text == "fix the /ask handler"
    # A newline or tab after the command (Shift+Enter in the composer) still ends it; the rest keeps its lines.
    multi = parse("/plan\nadd login\nwith tests")
    assert multi.mode == "plan" and multi.text == "add login\nwith tests"
    assert parse("/test\textra").command == "test" and parse("/test\textra").text == "extra"
    assert parse("/compact\n").command == "compact" and parse("/compact\n").text == ""
    assert parse("").text == "" and parse("").mode is None


def test_title_from() -> None:
    assert title_from("Fix   the\nbug") == "Fix the bug"
    long = title_from("word " * 40)
    assert long.endswith("...") and len(long) <= 63
    assert title_from("   ") == "New session"


def test_extract_json() -> None:
    assert extract_json('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert extract_json('Sure: {"a": {"b": 2}} done') == '{"a": {"b": 2}}'
    assert extract_json("no json") == "no json"


def test_render_history() -> None:
    msgs = [
        Message(role="user", content={"text": "fix add"}),
        Message(role="assistant", content={"text": "x" * 3000}),
        Message(role="assistant", content={"text": ""}),
    ]
    out = render_history(msgs)
    assert out.startswith("## Earlier in this session\nUser: fix add\n\nAssistant: ")
    assert out.endswith(" [...]")
    assert render_history([]) == ""


def test_sse_format() -> None:
    assert sse_format(7, "x.y", {"a": "é"}) == 'id: 7\nevent: x.y\ndata: {"a":"é"}\n\n'


def test_transcript_reducer() -> None:
    events = [
        (
            1,
            "message.created",
            {"message_id": "m1", "role": "user", "content": {"text": "hi", "mode": "build"}},
        ),
        (2, "session.status", {"status": "running", "reason": None}),
        (
            3,
            "run.started",
            {"run_id": "r1", "role": "open_executor", "tier": "open", "model_id": "m", "task_id": None},
        ),
        (4, "message.delta", {"message_id": "a1", "run_id": "r1", "text": "Hel"}),
        (5, "message.delta", {"message_id": "a1", "run_id": "r1", "text": "lo"}),
        (6, "tool.started", {"run_id": "r1", "call_id": "c1", "tool": "bash", "args_summary": "ls"}),
        (7, "tool.output", {"call_id": "c1", "chunk": "a\n"}),
        (8, "tool.output", {"call_id": "c1", "chunk": "b\n"}),
        (9, "message.completed", {"message_id": "a1", "run_id": "r1", "text": "Hello", "model_id": "m"}),
        (
            10,
            "tool.completed",
            {"call_id": "c1", "status": "ok", "exit_code": 0, "summary": "2 lines", "duration_ms": 5},
        ),
        (
            11,
            "file.changed",
            {"path": "a.py", "change": "modified", "additions": 1, "deletions": 1, "call_id": "c1"},
        ),
        (
            12,
            "approval.requested",
            {"approval_id": "p1", "kind": "command", "payload": {"command": "git push"}, "status": "pending"},
        ),
        (
            13,
            "approval.decided",
            {"approval_id": "p1", "kind": "command", "payload": {}, "status": "allowed"},
        ),
        (14, "cost.updated", {"session_cost_usd": "0.01", "est_frontier_cost_usd": "0.1"}),
        (
            15,
            "run.completed",
            {
                "run_id": "r1",
                "role": "open_executor",
                "tier": "open",
                "model_id": "m",
                "task_id": None,
                "outcome": "finished",
            },
        ),
        (16, "error", {"code": "x", "message": "y", "retryable": False}),
        (17, "session.status", {"status": "idle", "reason": None}),
        (18, "unknown.type", {}),
    ]
    t = reduce_events(events)
    kinds = [(i["kind"], i["seq"]) for i in t.items]
    assert kinds == [
        ("message", 1),
        ("run", 3),
        ("message", 4),
        ("tool", 6),
        ("file", 11),
        ("approval", 12),
        ("error", 16),
    ]
    assistant = t.items[2]
    assert assistant["text"] == "Hello" and assistant["streaming"] is False and assistant["model_id"] == "m"
    tool = t.items[3]
    assert tool["output"] == "a\nb\n" and tool["status"] == "ok" and tool["exit_code"] == 0
    assert t.items[1]["outcome"] == "finished" and t.items[1]["status"] == "done"
    assert t.items[5]["status"] == "allowed"
    assert t.status == "idle" and t.cost == {"session_cost_usd": "0.01", "est_frontier_cost_usd": "0.1"}
    assert t.last_seq == 18


def test_transcript_caps_tool_output() -> None:
    big = "x" * 4096
    events = [(1, "tool.started", {"run_id": "r", "call_id": "c", "tool": "bash", "args_summary": ""})]
    events += [(i + 2, "tool.output", {"call_id": "c", "chunk": big}) for i in range(20)]
    t = reduce_events(events)
    assert len(t.items[0]["output"]) == TOOL_OUTPUT_CHARS and t.items[0]["truncated"] is True


async def test_ask_run_ends_on_a_text_answer(tmp_path: Path) -> None:
    """Ask runs have no finish tool: the first answer without tool calls ends the run (no nudge)."""
    fake = write_script(tmp_path, "ask", "    - say: The answer.\n")
    state, deps, *_ = make(fake, "ask")
    state.tools = tools_for("ask")
    out = await executor_loop(state, deps)
    assert out.kind == OutcomeKind.FINISHED and out.summary == "The answer."
    assert state.steps == 1 and not state.nudged


def test_transcript_closes_open_tools_of_an_interrupted_run() -> None:
    t = reduce_events(
        [
            (
                1,
                "run.started",
                {"run_id": "r", "role": "x", "tier": "open", "model_id": "m", "task_id": None},
            ),
            (2, "tool.started", {"run_id": "r", "call_id": "c", "tool": "bash", "args_summary": "sleep"}),
            (
                3,
                "run.completed",
                {
                    "run_id": "r",
                    "role": "x",
                    "tier": "open",
                    "model_id": "m",
                    "task_id": None,
                    "outcome": "interrupted",
                },
            ),
        ]
    )
    assert t.items[1]["status"] == "interrupted" and t.items[0]["outcome"] == "interrupted"
