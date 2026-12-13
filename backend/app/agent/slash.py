"""Slash commands and `@file` mentions in a user message (FR-S7, plan 7.6).

`/plan`, `/build` and `/ask` set the mode of this turn. `/review`, `/test` and `/compact` are server commands (M7);
`/cost`, `/undo` and `/clear` are handled by the web app and never reach the server as text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MODE_COMMANDS = {"/plan": "plan", "/build": "build", "/ask": "ask"}
SERVER_COMMANDS = frozenset({"/review", "/test", "/compact"})

_MENTION = re.compile(r"(?<![\w/])@([A-Za-z0-9_.\-/]+[A-Za-z0-9_\-])")


@dataclass(frozen=True)
class ParsedMessage:
    text: str
    mode: str | None = None
    command: str | None = None
    mentions: list[str] = field(default_factory=list)


def parse(text: str) -> ParsedMessage:
    raw = text.strip()
    mode: str | None = None
    command: str | None = None
    # Any whitespace ends the command, as in the web app: "/plan" then Shift+Enter is still a plan request.
    head, rest = [*raw.split(maxsplit=1), "", ""][:2]
    word = head.lower()
    if word in MODE_COMMANDS:
        mode, raw = MODE_COMMANDS[word], rest.strip()
    elif word in SERVER_COMMANDS:
        command, raw = word[1:], rest.strip()
    mentions = list(dict.fromkeys(m.rstrip(".") for m in _MENTION.findall(raw)))
    return ParsedMessage(text=raw, mode=mode, command=command, mentions=mentions)


def title_from(text: str, limit: int = 60) -> str:
    """A first title from the message text; the small model may improve it later."""
    line = " ".join(text.split())
    if len(line) <= limit:
        return line or "New session"
    cut = line[:limit].rsplit(" ", 1)[0]
    return (cut or line[:limit]) + "..."
