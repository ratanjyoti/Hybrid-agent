"""Loop detection (plan 5.4, trigger E4).

- the same tool with the same arguments `repeat_threshold` times (default 3) with no change in files or test results
  in between
- `no_progress_steps` steps (default 8) in a row with no change in files or test results and no new tool call (a call
  with arguments not seen before in this run, such as reading a new file, counts as new information; ADR 0003)
- the same lines of the same file read again `reread_threshold` times (default 4) with no change in files or test
  results, whatever offset and limit each read used (ADR 0025: a model read one file 11 times in 29 steps, each with a
  slightly different range, so no two calls were the same). A read counts as a re-read when at least half of its lines
  were read before (ADR 0032): reading a file in parts whose edges share a line is not a loop.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from app.agent.compaction import covered_lines, read_range

IGNORED = frozenset({"todo_write", "finish"})


def call_key(name: str, args: dict[str, Any]) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)


class LoopDetector:
    def __init__(
        self, repeat_threshold: int = 3, no_progress_steps: int = 8, reread_threshold: int = 4
    ) -> None:
        self.repeat_threshold = repeat_threshold
        self.no_progress_steps = no_progress_steps
        self.reread_threshold = reread_threshold
        self.counts: Counter[str] = Counter()
        self.seen: set[str] = set()
        self.stall = 0
        # Since the last change: the line ranges read per file, and how often lines already read were read again.
        self.ranges: dict[str, list[tuple[int, int]]] = {}
        self.rereads: Counter[str] = Counter()

    def forget(self, calls: list[tuple[str, dict[str, Any]]]) -> None:
        """Drop the repeat counts of calls whose output was hidden (masking) or summarised (compaction): the
        model was told to run them again, so the next call is not a repeat. The no-progress rule still applies."""
        for name, args in calls:
            self.counts.pop(call_key(name, args), None)

    def forget_all(self) -> None:
        """Compaction summarised the earlier outputs: reading again is not a repeat, and not a re-read either."""
        self.counts.clear()
        self.ranges.clear()
        self.rereads.clear()

    def _reread(
        self, calls: list[tuple[str, dict[str, Any]]], reads: list[tuple[str, int, int]] | None
    ) -> str | None:
        """Count reads of lines already read since the last change: a read is a re-read when at least half of its
        lines were read before (ADR 0032). Masking does not reset this (unlike the repeat count): the newest view of
        each file stays visible (ADR 0025), so reading the same lines again and again is a loop. `reads` are the
        (path, first, last) lines each read showed (ADR 0026); without it, the lines asked for."""
        if reads is None:
            reads = [
                (str(args.get("path") or ""), *read_range(args))
                for name, args in calls
                if name == "read_file"
            ]
        for path, start, end in reads:
            if not path:
                continue
            seen = self.ranges.setdefault(path, [])
            if 2 * covered_lines(start, end, seen) >= end - start + 1:
                self.rereads[path] += 1
                if self.rereads[path] >= self.reread_threshold:
                    return f"{path} was read {self.rereads[path] + 1} times and nothing changed"
            seen.append((start, end))
        return None

    def observe(
        self,
        calls: list[tuple[str, dict[str, Any]]],
        progressed: bool,
        reads: list[tuple[str, int, int]] | None = None,
    ) -> str | None:
        """Record one step's tool calls. Returns the reason when a loop is detected."""
        keys = [call_key(n, a) for n, a in calls if n not in IGNORED]
        new_info = any(k not in self.seen for k in keys)
        self.seen.update(keys)
        if progressed:
            self.counts.clear()
            self.ranges.clear()
            self.rereads.clear()
        self.counts.update(keys)
        reread = self._reread(calls, reads)
        for k in keys:
            if self.counts[k] >= self.repeat_threshold:
                name = k.split(":", 1)[0]
                return f"{name} was called {self.counts[k]} times with the same arguments and nothing changed"
        if reread:
            return reread
        self.stall = 0 if (progressed or new_info) else self.stall + 1
        if self.stall >= self.no_progress_steps:
            return f"{self.stall} steps without a change in files or test results"
        return None
