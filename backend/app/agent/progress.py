"""Progress between failed attempts of one task (ADR 0012). Rules only, no model call.

Each failed check becomes an `Attempt` snapshot. Two snapshots are compared to answer "is the model getting closer?":
fewer failing tests, more passing tests, or a failure at a later stage of the ladder count as progress; tests that
passed before and fail now count as a regression. Error similarity (difflib on the normalised error lines, no
embedding model) tells a recurring problem from a new one when the exact signature differs.
"""

from __future__ import annotations

import difflib
import hashlib
from dataclasses import dataclass, field
from typing import Literal

from app.agent.envcheck import EnvIssue
from app.agent.envcheck import classify as classify_env
from app.agent.signature import error_core, loose_signature
from app.agent.verifier import LADDER, VerificationReport

# ADR 0016: the logic check runs after the whole ladder, so failing there is further along than failing a test.
STAGE_RANK = (*LADDER, "logic")

Verdict = Literal["first", "progress", "regression", "stalled", "changed"]

SIMILAR_AT = 0.85  # error cores this alike are the same problem (starting value, tuned with evaluations)


@dataclass(frozen=True)
class Attempt:
    """One failed round of checks."""

    stage: str
    stage_index: int
    signature: str
    loose: str
    core: str
    failing: frozenset[str]
    passed: int | None  # tests passed in the `test` stage, when it ran and could be counted
    bad: int | None  # tests failed + errors in the failed stage, when counted
    diff_hash: str
    diff_lines: int
    env: EnvIssue | None = None


@dataclass(frozen=True)
class Delta:
    """How the latest attempt compares with the one before."""

    verdict: Verdict
    fixed: tuple[str, ...] = ()
    broke: tuple[str, ...] = ()
    similarity: float = 0.0  # highest similarity to any earlier attempt of the task
    code_changed: bool = True
    notes: tuple[str, ...] = field(default_factory=tuple)

    def describe(self) -> str:
        parts: list[str] = [self.verdict]
        if self.fixed:
            parts.append(f"fixed {len(self.fixed)}")
        if self.broke:
            parts.append(f"broke {len(self.broke)}")
        if not self.code_changed:
            parts.append("no code change")
        if self.similarity:
            parts.append(f"similarity {self.similarity:.2f}")
        return ", ".join(parts)


def _count(tests: dict[str, object] | None, *keys: str) -> int | None:
    if not tests:
        return None
    total, found = 0, False
    for k in keys:
        v = tests.get(k)
        if isinstance(v, int):
            total, found = total + v, True
    return total if found else None


def diff_digest(diff: str) -> tuple[str, int]:
    """A hash of the pending diff and its number of changed lines."""
    lines = sum(
        1 for ln in diff.splitlines() if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
    )
    return hashlib.sha1(diff.encode("utf-8", "replace"), usedforsecurity=False).hexdigest(), lines


def snapshot(report: VerificationReport, diff: str) -> Attempt:
    failed = report.failed
    if failed is None:
        raise ValueError("snapshot() needs a failed report")
    tests = report.tests  # counts of the `test` stage when it ran
    stage_tests = failed.tests if failed.tests is not None else (tests if failed.stage == "test" else None)
    bad = _count(stage_tests, "failed", "errors")
    if bad is None and failed.failing_tests:
        bad = len(failed.failing_tests)
    output = failed.excerpt
    digest, lines = diff_digest(diff)
    return Attempt(
        stage=failed.stage,
        stage_index=STAGE_RANK.index(failed.stage) if failed.stage in STAGE_RANK else -1,
        signature=failed.signature or "",
        loose=loose_signature(failed.stage, output),
        core=error_core(failed.stage, failed.failing_tests, output),
        failing=frozenset(failed.failing_tests),
        passed=_count(tests, "passed"),
        bad=bad,
        diff_hash=digest,
        diff_lines=lines,
        env=classify_env(failed.stage, output),
    )


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def compare(history: list[Attempt], cur: Attempt) -> Delta:
    """Compare `cur` with the last attempt in `history` (all earlier attempts of the task, oldest first)."""
    sim = max((similarity(a.core, cur.core) for a in history), default=0.0)
    if not history:
        return Delta("first", similarity=0.0)
    prev = history[-1]
    code_changed = cur.diff_hash != prev.diff_hash
    fixed = tuple(sorted(prev.failing - cur.failing))
    new_failing = tuple(sorted(cur.failing - prev.failing))
    notes: list[str] = []

    if cur.stage_index > prev.stage_index >= 0:
        notes.append(f"the checks now get past {prev.stage} and fail at {cur.stage}")
        return Delta("progress", fixed, (), sim, code_changed, tuple(notes))
    if 0 <= cur.stage_index < prev.stage_index:
        notes.append(f"the checks now fail earlier, at {cur.stage} instead of {prev.stage}")
        return Delta("regression", fixed, new_failing, sim, code_changed, tuple(notes))

    # Same stage: compare test results.
    lost = (prev.passed - cur.passed) if cur.passed is not None and prev.passed is not None else 0
    passed_drop, passed_gain = lost > 0, lost < 0
    more_bad = cur.bad is not None and prev.bad is not None and cur.bad > prev.bad
    if passed_drop and (new_failing or more_bad):
        notes.append(f"{lost} test(s) that passed now fail")
        return Delta("regression", fixed, new_failing, sim, code_changed, tuple(notes))
    fewer_bad = cur.bad is not None and prev.bad is not None and cur.bad < prev.bad
    if (fewer_bad or passed_gain or (fixed and not new_failing)) and not passed_drop:
        if fixed:
            notes.append(f"{len(fixed)} failing test(s) now pass")
        return Delta("progress", fixed, new_failing, sim, code_changed, tuple(notes))
    if not code_changed or cur.signature == prev.signature or sim >= SIMILAR_AT:
        return Delta("stalled", fixed, new_failing, sim, code_changed, tuple(notes))
    return Delta("changed", fixed, new_failing, sim, code_changed, tuple(notes))
