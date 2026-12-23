"""FakeModel: scripted responses for demo mode and tests (LLM_MODE=fake). No network, no cost.

A script is a YAML file in app/llm/fake_scripts/ (demo scripts) or tests/fixtures/fake_scripts/ (test scenarios):

    name: bugfix-demo
    match: "(?i)fix|bug"          # regex on the first user request; scripts with `match` are tried before `default`
    roles:
      intake:
        - json: {type: bugfix, needs_plan: false, risk_tags: [], est_files: 1, hard: false, summary: "..."}
      open_executor:
        - say: "Looking at the code first."
          tools: [{name: search, args: {pattern: "def add"}}, {name: read_file, args: {path: "app.py"}}]
        - tools: [{name: finish, args: {status: done, summary: "Fixed add()."}}]
      default:
        - say: "OK."

A request that contains the tag `[fake:<name>]` uses the script with that name (plan section 14); otherwise the first
script whose `match` fits is used, else `default`.

The step for a call is picked by the number of assistant messages already in the run's conversation (one run = one
conversation). Past the end, the model calls `finish` if that tool is offered, else says "Done.".
Special steps for tests: `error: rate_limit | server_error | auth | context` raises that provider error once per
(run, step); `raw_tool_call: {name, arguments}` returns unparseable arguments; `reasoning: N` makes the model think N
tokens before it answers, so a call whose max_tokens is N or less gets only reasoning and no text (as a reasoning
model does when its limit runs out).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from app.llm.usage import TokenUsage

CHARS_PER_TOKEN = 4


@dataclass
class FakeToolCall:
    name: str
    arguments: str


@dataclass
class FakeResponse:
    text: str
    tool_calls: list[FakeToolCall] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    error: str | None = None
    script: str = "default"
    step: int = 0


@dataclass
class Script:
    name: str
    match: re.Pattern[str] | None
    roles: dict[str, list[dict[str, Any]]]


def _tokens(value: Any) -> int:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return max(1, len(text) // CHARS_PER_TOKEN)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


PACK_PREFIX = "## FILES as they were when this run started"  # app.agent.taskpack.PACK_HEADER (ADR 0013)
FRESH_PREFIX = "## FRESH RETRY"  # TaskRunner.repair_note (ADR 0013)
NOT_THE_REQUEST = (PACK_PREFIX, FRESH_PREFIX)
ADVICE_MARK = "## ADVICE from the advisor"  # context.task_message
HANDOFF_MARK = "## HANDOFF from an earlier attempt"  # context.render_handoff
# ADR 0016: the logic check's three calls (app.agent.logic_check); a script gives each its own steps, e.g. `checker@hunt`.
LOGIC_MARKS = {"## LOGIC CONTRACT": "contract", "## LOGIC HUNT": "hunt", "## LOGIC CONFIRM": "confirm"}
# ADR 0052: a confirm call that carries the executor's objection (app.agent.logic_check.OBJECTION_MARK) tries
# `checker@objection` first: a single-turn call is always step 0, so the second look needs its own key.
OBJECTION_MARK = "## THE DEVELOPER'S OBJECTION"


def agree_with_first_look(message: str) -> dict[str, Any]:
    """The demo intake analysis: the first look of the analyst's message, as an IntakeAnalysis (ADR 0029)."""
    m = FIRST_LOOK.search(message)
    try:
        look: dict[str, Any] = json.loads(m.group(1)) if m else {}
    except json.JSONDecodeError:
        look = {}
    est = int(look.get("est_files") or 1)
    return {
        "type": look.get("type") or "feature",
        "summary": look.get("summary") or "",
        "affected_files": [],
        "scope": "one_file" if est <= 1 else "few_files",
        "hard": bool(look.get("hard")),
        "risks": [{"tag": t, "evidence": "from the first look"} for t in look.get("risk_tags") or []],
        "needs_plan": bool(look.get("needs_plan")),
        "confidence": 0.5,
        # ADR 0053: a scripted first look decides whether the agent asks the user.
        "clarity": look.get("clarity") or "clear",
        "questions": look.get("questions") or [],
    }


def first_request(messages: list[dict[str, Any]]) -> str:
    """The user's request: the last plain user message before the first assistant message."""
    request = ""
    for m in messages:
        if m.get("role") == "assistant":
            break
        if m.get("role") == "user":
            text = _content_text(m.get("content"))
            if not text.startswith(NOT_THE_REQUEST):  # the task pack and a fresh-retry note follow the task
                request = text
    return request


def run_variants(role: str, messages: list[dict[str, Any]]) -> list[str]:
    """Script keys for this kind of run, most specific first (ADR 0013): `<role>@fresh` after a fresh retry,
    `<role>@advised` for a run with the advisor's plan, `<role>@handoff` for a run after an escalation or restart.
    A new run starts at step 0 again, so these keys let a script give it different steps."""
    users = [_content_text(m.get("content")) for m in messages if m.get("role") == "user"]
    request = first_request(messages)
    out = []
    if any(u.startswith(FRESH_PREFIX) for u in users):
        out.append(f"{role}@fresh")
    if ADVICE_MARK in request:
        out.append(f"{role}@advised")
    if HANDOFF_MARK in request:
        out.append(f"{role}@handoff")
    for mark, kind in LOGIC_MARKS.items():
        if request.startswith(mark):
            if kind == "confirm" and OBJECTION_MARK in request:
                out += [f"{role}@objection", f"{ROLE_ALIASES.get(role, role)}@objection"]
            out += [f"{role}@{kind}", f"{ROLE_ALIASES.get(role, role)}@{kind}"]
    return out


TAG = re.compile(r"\[fake:([A-Za-z0-9_.-]+)\]")
TASK_KEY = re.compile(
    r"^## TASK (\S+)$", re.M
)  # steps under `<role>@<task key>` apply to that plan task only
REVIEW_APPROVE = {"verdict": "approve", "issues": []}
# Without a script, the logic check finds nothing to test (ADR 0016), so demo and test runs are unchanged by it.
LOGIC_DEFAULTS: dict[str, dict[str, Any]] = {
    "contract": {"requirements": [], "assumptions": [], "testable": False},
    "hunt": {"tests": []},
    "confirm": {"judgements": []},
}
# Without a script, the intake's code analysis (ADR 0029) agrees with the first look it is shown, so demo and test
# runs classify a request as before. The first look is the fenced JSON block of the analyst's message.
FIRST_LOOK = re.compile(r"## First look[^\n]*\n```json\n(\{.*?\})\n```", re.S)
# Roles whose script catch-all steps (chat replies) would be wrong: they get their JSON defaults instead.
JSON_ROLES = frozenset({"checker", "intake_analyst"})
# Roles added by ADR 0013 and 0016 use the steps scripted for the role they split from, unless a script names them.
ROLE_ALIASES = {"reviewer_lite": "reviewer", "planner_deep": "planner", "checker_deep": "checker"}


class FakeModel:
    def __init__(self, scripts_dir: Path | list[Path]) -> None:
        self.scripts: list[Script] = []
        dirs = scripts_dir if isinstance(scripts_dir, list) else [scripts_dir]
        paths = [p for d in dirs for p in sorted(Path(d).glob("*.yaml"))]
        for path in paths:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            pattern = data.get("match")
            self.scripts.append(
                Script(
                    name=str(data.get("name") or path.stem),
                    match=re.compile(pattern) if pattern else None,
                    roles={str(k): list(v or []) for k, v in (data.get("roles") or {}).items()},
                )
            )
        self.scripts.sort(key=lambda s: (s.match is None, s.name))
        self._errors_raised: set[tuple[str, int, str]] = set()

    def pick(self, messages: list[dict[str, Any]]) -> Script:
        request = first_request(messages)
        tag = TAG.search(request)
        if tag:
            for script in self.scripts:
                if script.name == tag.group(1):
                    return script
        for script in self.scripts:
            if script.match is not None and script.match.search(request):
                return script
        for script in self.scripts:
            if script.name == "default":
                return script
        return Script("empty", None, {})

    def respond(
        self,
        *,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        cache_mode: str = "auto",
        run_key: str = "",
        max_tokens: int | None = None,
    ) -> FakeResponse:
        script = self.pick(messages)
        task_key = TASK_KEY.search(first_request(messages))
        variants = [f"{role}@{task_key.group(1)}"] if task_key else []
        variants += run_variants(role, messages)
        steps = (
            next((script.roles[v] for v in variants if script.roles.get(v)), None)
            or script.roles.get(role)
            or script.roles.get(ROLE_ALIASES.get(role, role))
            # A script's catch-all steps are chat replies; the logic check and the intake analysis need JSON.
            or (script.roles.get("default") if ROLE_ALIASES.get(role, role) not in JSON_ROLES else None)
            or []
        )
        step_no = sum(1 for m in messages if m.get("role") == "assistant")
        tool_names = {t.get("function", {}).get("name") for t in tools or []}
        step: dict[str, Any]
        if step_no < len(steps):
            step = steps[step_no]
        elif ROLE_ALIASES.get(role, role) == "reviewer" and step_no == 0:
            step = {"json": REVIEW_APPROVE}
        elif ROLE_ALIASES.get(role, role) == "checker" and step_no == 0:
            kind = next(
                (k for m, k in LOGIC_MARKS.items() if first_request(messages).startswith(m)), "contract"
            )
            step = {"json": LOGIC_DEFAULTS[kind]}
        elif role == "intake_analyst" and step_no == 0:
            step = {"json": agree_with_first_look(first_request(messages))}
        elif "finish" in tool_names:
            step = {"tools": [{"name": "finish", "args": {"status": "done", "summary": "Done."}}]}
        else:
            step = {"say": "Done."}

        error = step.get("error")
        if error:
            key = (run_key or first_request(messages), step_no, str(error))
            if key not in self._errors_raised:
                self._errors_raised.add(key)
                return FakeResponse(text="", error=str(error), script=script.name, step=step_no)
            # The error was raised once; the retry gets the step's normal content.

        thinking = int(step.get("reasoning") or 0)
        if thinking and max_tokens is not None and max_tokens <= thinking:
            # The whole limit went on reasoning: no answer.
            usage = replace(self._usage(messages, tools, "", [], cache_mode), reasoning=max_tokens)
            return FakeResponse(text="", usage=usage, script=script.name, step=step_no)

        request = first_request(messages)
        text = str(step.get("say", "")).replace("{request}", request[:200])
        if "json" in step:
            text = json.dumps(step["json"])
        calls = [
            FakeToolCall(str(c["name"]), json.dumps(c.get("args") or {}, sort_keys=True))
            for c in step.get("tools") or []
        ]
        raw = step.get("raw_tool_call")
        if raw:
            calls.append(
                FakeToolCall(str(raw.get("name", "read_file")), str(raw.get("arguments", "{bad json")))
            )
        usage = replace(self._usage(messages, tools, text, calls, cache_mode), reasoning=thinking)
        return FakeResponse(text=text, tool_calls=calls, usage=usage, script=script.name, step=step_no)

    @staticmethod
    def _usage(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        text: str,
        calls: list[FakeToolCall],
        cache_mode: str,
    ) -> TokenUsage:
        """Plausible token counts: the prefix up to the last assistant message is a cache read on later steps."""
        sizes = [_tokens(m.get("content") or "") + _tokens(m.get("tool_calls") or "") for m in messages]
        tools_tokens = _tokens(tools) if tools else 0
        last_assistant = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
        out = _tokens(text) if text else 0
        out += sum(_tokens(c.arguments) + 5 for c in calls)
        if cache_mode == "none":
            return TokenUsage(input_uncached=tools_tokens + sum(sizes), output=out)
        if last_assistant < 0:
            prefix = tools_tokens + sum(sizes[:2])  # system + project context (cache breakpoints 1 and 2)
            rest = sum(sizes[2:])
            if cache_mode == "explicit":
                return TokenUsage(input_uncached=rest, cache_write=prefix, output=out)
            return TokenUsage(input_uncached=prefix + rest, output=out)
        cached = tools_tokens + sum(sizes[: last_assistant + 1])
        new = sum(sizes[last_assistant + 1 :])
        if cache_mode == "explicit":
            return TokenUsage(input_uncached=0, cache_read=cached, cache_write=new, output=out)
        return TokenUsage(input_uncached=new, cache_read=cached, output=out)
