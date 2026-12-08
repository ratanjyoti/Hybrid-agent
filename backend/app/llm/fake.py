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
(run, step); `raw_tool_call: {name, arguments}` returns unparseable arguments.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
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


def first_request(messages: list[dict[str, Any]]) -> str:
    """The user's request: the last plain user message before the first assistant message."""
    request = ""
    for m in messages:
        if m.get("role") == "assistant":
            break
        if m.get("role") == "user":
            request = _content_text(m.get("content"))
    return request


TAG = re.compile(r"\[fake:([A-Za-z0-9_.-]+)\]")
TASK_KEY = re.compile(
    r"^## TASK (\S+)$", re.M
)  # steps under `<role>@<task key>` apply to that plan task only
REVIEW_APPROVE = {"verdict": "approve", "issues": []}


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
    ) -> FakeResponse:
        script = self.pick(messages)
        task_key = TASK_KEY.search(first_request(messages))
        steps = (
            (script.roles.get(f"{role}@{task_key.group(1)}") if task_key else None)
            or script.roles.get(role)
            or script.roles.get("default")
            or []
        )
        step_no = sum(1 for m in messages if m.get("role") == "assistant")
        tool_names = {t.get("function", {}).get("name") for t in tools or []}
        step: dict[str, Any]
        if step_no < len(steps):
            step = steps[step_no]
        elif role == "reviewer" and step_no == 0:
            step = {"json": REVIEW_APPROVE}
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
        usage = self._usage(messages, tools, text, calls, cache_mode)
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
