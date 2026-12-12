"""Loop detection (plan 5.4, trigger E4).

- the same tool with the same arguments `repeat_threshold` times (default 3) with no change in files or test results
  in between
- `no_progress_steps` steps (default 8) in a row with no change in files or test results and no new tool call (a call
  with arguments not seen before in this run, such as reading a new file, counts as new information; ADR 0003)
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

IGNORED = frozenset({"todo_write", "finish"})


def call_key(name: str, args: dict[str, Any]) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)


class LoopDetector:
    def __init__(self, repeat_threshold: int = 3, no_progress_steps: int = 8) -> None:
        self.repeat_threshold = repeat_threshold
        self.no_progress_steps = no_progress_steps
        self.counts: Counter[str] = Counter()
        self.seen: set[str] = set()
        self.stall = 0

    def forget(self, calls: list[tuple[str, dict[str, Any]]]) -> None:
        """Drop the repeat counts of calls whose output was hidden (masking) or summarised (compaction): the
        model was told to run them again, so the next call is not a repeat. The no-progress rule still applies."""
        for name, args in calls:
            self.counts.pop(call_key(name, args), None)

    def forget_all(self) -> None:
        self.counts.clear()

    def observe(self, calls: list[tuple[str, dict[str, Any]]], progressed: bool) -> str | None:
        """Record one step's tool calls. Returns the reason when a loop is detected."""
        keys = [call_key(n, a) for n, a in calls if n not in IGNORED]
        new_info = any(k not in self.seen for k in keys)
        self.seen.update(keys)
        if progressed:
            self.counts.clear()
        self.counts.update(keys)
        for k in keys:
            if self.counts[k] >= self.repeat_threshold:
                name = k.split(":", 1)[0]
                return f"{name} was called {self.counts[k]} times with the same arguments and nothing changed"
        self.stall = 0 if (progressed or new_info) else self.stall + 1
        if self.stall >= self.no_progress_steps:
            return f"{self.stall} steps without a change in files or test results"
        return None
