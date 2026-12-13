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


# read_file (ADR 0026): a long window ends after its last whole line that fits, never with a hole in the middle, and
# says which lines it showed. Cutting out the middle (truncate_for_model) made models re-read the same file again and
# again to find the lines they were never shown.
READ_MAX_CHARS = 12_000
_READ_FOOTER = re.compile(r"\n\[lines (\d+)-(\d+) of (\d+); call read_file with offset=\d+ for more\]$")
# The sandbox's fileops.py shows at most 2,000 characters of one line and ends a cut line with this marker. A cut line
# must never be written back, so write_file and str_replace refuse new text that carries it.
CUT_LINE_MARKER = re.compile(r"\[\.\.\. \d+ more characters on this line\]")


def cut_read_window(numbered: str, start: int, end: int, limit: int = READ_MAX_CHARS) -> tuple[str, int]:
    """Numbered lines `start`..`end` (one per line), cut after the last whole line within `limit` characters.

    Returns the text and the number of the last line kept; at least one line is always kept."""
    if len(numbered) <= limit:
        return numbered, end
    lines = numbered.split("\n")
    size = kept = 0
    for line in lines:
        if kept and size + len(line) + 1 > limit:
            break
        size += len(line) + 1
        kept += 1
    return "\n".join(lines[:kept]), start + kept - 1


def read_footer(start: int, end: int, total: int) -> str:
    return f"\n[lines {start}-{end} of {total}; call read_file with offset={end + 1} for more]"


def shown_lines(content: str) -> tuple[int, int] | None:
    """The lines a read_file result showed, when it did not reach the end of the file (from its footer)."""
    m = _READ_FOOTER.search(content)
    return (int(m.group(1)), int(m.group(2))) if m else None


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
