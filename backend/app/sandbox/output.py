"""Output shaping for model context and events."""

from __future__ import annotations

HEAD_CHARS = 2000
TAIL_CHARS = 8000


def truncate_for_model(text: str, head: int = HEAD_CHARS, tail: int = TAIL_CHARS) -> str:
    """First `head` + last `tail` characters with a marker (plan section 5.6)."""
    if len(text) <= head + tail:
        return text
    omitted = len(text) - head - tail
    return f"{text[:head]}\n[... {omitted} characters omitted ...]\n{text[-tail:]}"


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
