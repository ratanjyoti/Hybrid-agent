"""Output shaping for model context and events."""

from __future__ import annotations

import re

HEAD_CHARS = 2000
TAIL_CHARS = 8000
# Command output (bash, run_tests) after filtering (ADR 0010): errors sit at the end, so the tail gets most of it.
COMMAND_HEAD_CHARS = 1500
COMMAND_TAIL_CHARS = 4500

# CSI (colours, cursor moves), OSC (window titles, hyperlinks) and the remaining two-character escapes.
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_DIGITS = re.compile(r"\d+")
SIMILAR_RUN_MIN = 4  # a run of at least this many similar lines keeps its first and last line only


def truncate_for_model(text: str, head: int = HEAD_CHARS, tail: int = TAIL_CHARS) -> str:
    """First `head` + last `tail` characters with a marker (plan section 5.6)."""
    if len(text) <= head + tail:
        return text
    omitted = len(text) - head - tail
    return f"{text[:head]}\n[... {omitted} characters omitted ...]\n{text[-tail:]}"


def _shape(line: str) -> str:
    """A line with its numbers removed: progress lines and counters share one shape."""
    return _DIGITS.sub("#", line.strip())


def clean_command_output(text: str) -> str:
    """Remove what costs tokens and tells the model nothing (ADR 0010):

    - terminal escape codes (colours, cursor moves)
    - progress bars redrawn with carriage returns: only the last state of each line is kept
    - runs of identical lines, and of at least 4 lines that differ only in numbers (download counters, "test_1 ok",
      "test_2 ok", ...): the first and last line stay, with a count of the lines in between
    - more than one blank line in a row
    """
    text = _ANSI.sub("", text).replace("\r\n", "\n")
    lines = [line.rsplit("\r", 1)[-1] if "\r" in line else line for line in text.split("\n")]
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            if out and not out[-1].strip():
                i += 1
                continue
            out.append("")
            i += 1
            continue
        j = i + 1
        while j < len(lines) and lines[j] == line:
            j += 1
        if j - i > 1:
            out.append(line)
            out.append(f"[... the line above repeated {j - i - 1} more times ...]")
            i = j
            continue
        shape = _shape(line)
        j = i + 1
        while j < len(lines) and lines[j].strip() and _shape(lines[j]) == shape:
            j += 1
        if j - i >= SIMILAR_RUN_MIN:
            out.append(line)
            out.append(f"[... {j - i - 2} similar lines omitted ...]")
            out.append(lines[j - 1])
            i = j
            continue
        out.append(line)
        i += 1
    return "\n".join(out).strip("\n")


def shape_command_output(text: str) -> str:
    """Command output as the model sees it: cleaned, then cut to the command limits."""
    return truncate_for_model(clean_command_output(text), COMMAND_HEAD_CHARS, COMMAND_TAIL_CHARS)


def last_lines(text: str, n: int) -> str:
    lines = text.rstrip("\n").split("\n")
    return "\n".join(lines[-n:])


class OutputBuffer:
    """Keeps the first and last part of a long stream without holding everything in memory."""

    def __init__(self, head: int = HEAD_CHARS, tail: int = 200_000) -> None:
        self._head_limit = head
        self._tail_limit = tail
        self._head: list[str] = []
        self._head_len = 0
        self._tail = ""
        self.total = 0

    def append(self, text: str) -> None:
        self.total += len(text)
        if self._head_len < self._head_limit:
            take = text[: self._head_limit - self._head_len]
            self._head.append(take)
            self._head_len += len(take)
            text = text[len(take) :]
        if text:
            self._tail = (self._tail + text)[-self._tail_limit :]

    def text(self) -> str:
        head = "".join(self._head)
        kept = len(head) + len(self._tail)
        if self.total > kept:
            return f"{head}\n[... {self.total - kept} characters omitted ...]\n{self._tail}"
        return head + self._tail
