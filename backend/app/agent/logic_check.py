"""Logic check (ADR 0016): after the verifier ladder passes, an independent model tries to break the change.

1. Contract: the checker model turns the user's request and the task into numbered requirements and the assumptions it
   had to make. It sees the request only, never the code, so the code cannot shape what "correct" means.
2. Hunt: the checker gets the contract, the diff and the project's check results, and writes up to `max_tests` small
   test files aimed at cases where the change could break a requirement (property-based where a library is there).
3. The backend runs each file alone in the sandbox with the project's own test runner, then removes it.
4. Failed files get a second look from the checker: a real violation, a wrong test, or an unclear requirement. Only a
   confirmed violation goes back to the executor, as a failing test with its output. Later rounds re-run the confirmed
   cases first, with no model call.
5. On a follow-up turn every step also sees the user's earlier requests in the session, so the contract keeps the
   rules a follow-up takes for granted (ADR 0052). An executor that finds a confirmed test at odds with the request
   says why in `finish(dispute=...)`; the checker then looks at that test again once per run, with the objection.

Outcomes: `passed` (at least one valid test ran and none broke a requirement), `violation`, `insufficient` (nothing
could be tested: a review is asked for), `skipped` (not a task for this check, or nothing a test can check).
"""

from __future__ import annotations

import hashlib
import re
import secrets
import shlex
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from app.agent.loop import RunCancelled
from app.agent.prompts import load, system_prompt
from app.agent.schemas import Contract, LogicHunt, LogicReview, LogicTest, schema_block
from app.agent.verifier import StageResult, Verifier, narrow_test_command
from app.core.logging import get_logger
from app.registry.schema import LogicCheckSettings
from app.sandbox.detect import VerifyConfig
from app.sandbox.manager import SandboxManager
from app.sandbox.output import clean_command_output

log = get_logger(__name__)

CONTRACT_MARK = "## LOGIC CONTRACT"  # app.llm.fake.LOGIC_MARKS
HUNT_MARK = "## LOGIC HUNT"
CONFIRM_MARK = "## LOGIC CONFIRM"
OBJECTION_MARK = "## THE DEVELOPER'S OBJECTION"  # app.llm.fake.OBJECTION_MARK (ADR 0052)
REQUEST_CHARS = 4000
# ADR 0052: the user's earlier requests in the session (the first one usually holds the spec), and an executor's
# objection to a confirmed test.
EARLIER_CHARS = 10000  # the first request (up to REQUEST_CHARS) and the newest ones (up to EARLIER_EACH each)
EARLIER_EACH = 2900
DISPUTE_CHARS = 2000
EARLIER_NOTE = (
    "The user request above follows these earlier requests in the same session, oldest first. A later request can "
    "change an earlier one, and the request above can change them all; otherwise what they ask still holds. Take the "
    "rules the request above relies on (ranges, formats, names) from them instead of assuming."
)
SET_ASIDE_NOTE = (
    "These tests were set aside earlier: the checker agreed with the coding model that they expect something the "
    "user did not ask for. Do not write them again, or other tests that expect the same thing, and do not rely on "
    "what they assumed."
)
KEPT_CHARS = 500  # one reason the checker gave for keeping a case against an objection
WITHDRAWN_REVIEW = "the logic check set aside a failing test after the coding model's objection"
SET_ASIDE_CODE_CHARS = 1500
DIFF_LINES = 800
SAMPLE_CHARS = 2500
CODE_CHARS = 4000
OUTPUT_CHARS = 2500
FEEDBACK_CASES = 2
MAX_TOKENS = 8000
SOURCE_EXT = frozenset(
    {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs"}
)
PY_EXT = (".py",)
JS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_TEST_NAME = re.compile(r"(^test_.*\.py$|_test\.py$|\.(test|spec)\.[cm]?[jt]sx?$|_test\.go$)")
_TEST_DIR = re.compile(r"(^|/)(tests?|__tests__|spec)/")
_DIFF_PATH = re.compile(r"^\+\+\+ b/(.+)$", re.M)
_DIFF_GIT = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.M)


# ---------------------------------------------------------------- pure helpers
def is_test_path(path: str) -> bool:
    return bool(_TEST_NAME.search(PurePosixPath(path).name) or _TEST_DIR.search(path))


def changed_paths(diff: str) -> list[str]:
    """Files a unified git diff touches (new and changed files; deleted ones keep their old path)."""
    out: list[str] = []
    for a, b in _DIFF_GIT.findall(diff):
        out.append(b if b != "/dev/null" else a)
    for p in _DIFF_PATH.findall(diff):
        if p not in out:
            out.append(p)
    return out


def changes_source(diff: str) -> bool:
    """True when the diff changes at least one source file that is not a test."""
    return any(PurePosixPath(p).suffix in SOURCE_EXT and not is_test_path(p) for p in changed_paths(diff))


def check_reason(settings: LogicCheckSettings, task_type: str, risk_tags: list[str], diff: str) -> str | None:
    """Why this task gets a logic check, or None."""
    if settings.mode == "off" or not changes_source(diff):
        return None
    if settings.mode == "always":
        return "logic check on every task"
    if risk_tags:
        return "risk: " + ", ".join(sorted(risk_tags))
    if task_type in settings.task_types:
        return f"{task_type} task"
    return None


@dataclass(frozen=True)
class FileRunner:
    """How one test file runs alone in this project."""

    language: str  # python | node
    style: str  # pytest | unittest | vitest | jest | node
    template: str  # with {target}
    ext: str  # default file extension

    def command(self, path: str) -> str:
        cmd = narrow_test_command(path, self.template)
        return f"PYTHONDONTWRITEBYTECODE=1 {cmd}" if self.language == "python" else cmd


_PY_WORDS = re.compile(r"\b(pytest|unittest|python3?)\b")
_JS_WORDS = re.compile(r"\b(vitest|jest|npm|pnpm|yarn|npx|node)\b")


def runner_for(cfg: VerifyConfig) -> FileRunner | None:
    """The project's way to run a single test file, from its verify config. None: no way known."""
    text = " ".join([cfg.test_narrow or "", *cfg.test]).lower()
    narrow = (cfg.test_narrow or "").lower()
    languages = set(cfg.languages)
    # The narrowed command says best how one file runs: a project can have both languages (a requirements file
    # added to a JS project, ADR 0050) or none detected (only .agent/agent.yaml).
    if _PY_WORDS.search(narrow) and not _JS_WORDS.search(narrow):
        languages = {"python"}
    elif _JS_WORDS.search(narrow) and not _PY_WORDS.search(narrow):
        languages = (languages & {"typescript", "javascript"}) or {"javascript"}
    elif not languages:  # e.g. a Python project without pyproject.toml: the test command tells
        if _PY_WORDS.search(text):
            languages.add("python")
        elif _JS_WORDS.search(text):
            languages.add("javascript")
    if "python" in languages:
        if cfg.test_narrow:
            style = (
                "unittest" if "unittest" in cfg.test_narrow and "pytest" not in cfg.test_narrow else "pytest"
            )
            return FileRunner("python", style, cfg.test_narrow, ".py")
        if "pytest" in text:
            return FileRunner("python", "pytest", "python -m pytest -q -p no:cacheprovider {target}", ".py")
        if "unittest" in text:
            return FileRunner("python", "unittest", "python -m unittest -v {target}", ".py")
        return None
    if {"typescript", "javascript"} & languages and cfg.test_narrow:
        style = "vitest" if "vitest" in text else "jest" if "jest" in text else "node"
        ext = ".ts" if "typescript" in languages else ".js"
        return FileRunner("node", style, cfg.test_narrow, ext)
    return None


def check_file_path(raw: str, n: int, runner: FileRunner, dirs: set[str], token: str) -> str:
    """Where test `n` is written: the checker's directory when it exists in the project, a name the project's runner
    picks up, and a token so that no project file is ever overwritten or removed."""
    p = PurePosixPath(raw.strip().lstrip("/") or "x")
    folder = str(p.parent) if ".." not in p.parts and str(p.parent) in dirs else ""
    if not folder:
        folder = next((d for d in ("tests", "test", "__tests__", "src") if d in dirs), "")
    ok = PY_EXT if runner.language == "python" else JS_EXT
    ext = p.suffix if p.suffix in ok else runner.ext
    name = f"test_logic_check_{n}_{token}.py" if ext == ".py" else f"logic_check_{n}_{token}.test{ext}"
    return f"{folder}/{name}" if folder and folder != "." else name


_LOAD_ERROR = re.compile(r"_FailedTest|Failed to import test module|SyntaxError|ModuleNotFoundError")


def classify_run(exit_code: int, timed_out: bool, parsed: dict[str, Any], output: str = "") -> str:
    """passed: the file ran and every test passed; failed: tests ran and some failed; error: it did not really run
    (a load or import error, no tests found, or a timeout), so it is no evidence either way."""
    if timed_out:
        return "error"
    passed, failed, errors = (int(parsed.get(k) or 0) for k in ("passed", "failed", "errors"))
    if exit_code == 0:
        return "passed" if passed > 0 else "error"
    if failed > 0:
        return "failed"
    if errors > 0 and parsed.get("source") == "unittest" and not _LOAD_ERROR.search(output):
        return "failed"  # unittest counts an exception from the code under test as an error, not a failure
    return "error"


def case_signature(test: LogicTest) -> str:
    code = " ".join(test.code.split())
    return hashlib.sha1(f"logic|{test.requirement}|{code}".encode(), usedforsecurity=False).hexdigest()


def case_name(n: int, test: LogicTest) -> str:
    label = test.idea.strip() or "case"
    return f"logic {test.requirement or 'R?'} #{n}: {label}"[:160]


def contract_text(contract: Contract) -> str:
    lines = [f"{r.id}: {r.text}" for r in contract.requirements]
    if contract.assumptions:
        lines.append("Assumptions: " + "; ".join(contract.assumptions))
    return "\n".join(lines)


def earlier_requests_text(texts: list[str], gap: bool = False) -> str:
    """The user's earlier requests in a session, oldest first, for a follow-up turn (ADR 0052). Each is cut at
    REQUEST_CHARS. The first one usually holds the spec, so it always stays; then the newest, as many as fit in
    EARLIER_CHARS (each later one cut at EARLIER_EACH, so the newest two always fit). `gap`: the caller left out
    requests between the first and the rest. A gap is marked."""
    items = [x.strip() for x in texts if x and x.strip()]
    if not items:
        return ""
    cut = [items[0] if len(items[0]) <= REQUEST_CHARS else items[0][:REQUEST_CHARS] + " [...]"]
    cut += [t if len(t) <= EARLIER_EACH else t[:EARLIER_EACH] + " [...]" for t in items[1:]]
    used, start = len(cut[0]), len(cut)
    while start > 1 and used + len(cut[start - 1]) <= EARLIER_CHARS:
        start -= 1
        used += len(cut[start])
    parts = [f"First request in this session:\n{cut[0]}"]
    if gap or start > 1:
        parts.append("[Some earlier requests are not shown here.]")
    parts += [f"Later request:\n{t}" for t in cut[start:]]
    return "\n\n".join(parts)


def _set_aside_part(set_aside: str) -> list[str]:
    return ["## TESTS SET ASIDE EARLIER\n" + SET_ASIDE_NOTE + "\n" + set_aside] if set_aside.strip() else []


def _earlier_part(earlier: str) -> list[str]:
    return (
        ["## EARLIER REQUESTS IN THIS SESSION\n" + EARLIER_NOTE + "\n\n" + earlier] if earlier.strip() else []
    )


def contract_message(
    request: str, title: str, description: str, acceptance: list[str], earlier: str = ""
) -> str:
    parts = [CONTRACT_MARK, "## USER REQUEST\n" + request.strip()[:REQUEST_CHARS], *_earlier_part(earlier)]
    task = (title.strip() + "\n\n" + description.strip()).strip()
    if task and task[:200] not in request:
        parts.append("## TASK\n" + task[:REQUEST_CHARS])
    if acceptance:
        parts.append("## ACCEPTANCE (from the plan)\n" + "\n".join(f"- {a}" for a in acceptance))
    return "\n\n".join(parts)


def hunt_message(
    request: str,
    contract: Contract,
    diff: str,
    checks: str,
    runner: FileRunner,
    property_lib: str | None,
    sample: str,
    earlier: str = "",
    set_aside: str = "",
) -> str:
    lines = diff.splitlines()
    if len(lines) > DIFF_LINES:
        diff = "\n".join(lines[:DIFF_LINES]) + f"\n[... {len(lines) - DIFF_LINES} lines cut ...]"
    how = [
        f"Language: {runner.language}; test style: {runner.style}.",
        f"Each file runs alone with: {runner.command('<file>')}",
        f"Property-based testing library: {property_lib or 'none available; write example-based tests'}.",
    ]
    parts = [
        HUNT_MARK,
        "## USER REQUEST\n" + request.strip()[:REQUEST_CHARS],
        *_earlier_part(earlier),
        "## REQUIREMENTS\n" + contract_text(contract),
        *_set_aside_part(set_aside),
        "## CHECKS THAT PASSED\n" + (checks or "none"),
        "## HOW YOUR TESTS RUN\n" + "\n".join(how),
    ]
    if sample:
        parts.append("## AN EXISTING TEST OF THIS PROJECT (for imports and style)\n```\n" + sample + "\n```")
    parts.append("## DIFF\n```diff\n" + diff + "\n```")
    return "\n\n".join(parts)


@dataclass
class CaseResult:
    n: int
    test: LogicTest
    path: str
    command: str
    status: str  # passed | failed | error
    output: str = ""
    passed_tests: int = 0  # tests in this file that passed (ADR 0045: a failed file can still hold evidence)


def confirm_message(
    request: str,
    contract: Contract,
    failed: list[CaseResult],
    earlier: str = "",
    dispute: str = "",
    set_aside: str = "",
    kept_before: dict[int, str] | None = None,
) -> str:
    """`kept_before`: by case number, why the checker kept that case against an earlier objection (ADR 0052)."""
    parts = [
        CONFIRM_MARK,
        "## USER REQUEST\n" + request.strip()[:REQUEST_CHARS],
        *_earlier_part(earlier),
        "## REQUIREMENTS\n" + contract_text(contract),
        *_set_aside_part(set_aside),
    ]
    for c in failed:
        parts.append(
            f"## FAILED TEST {c.n} (requirement {c.test.requirement or '?'}: {c.test.idea})\n"
            f"```\n{c.test.code[:CODE_CHARS]}\n```\nOutput:\n```\n{c.output[-OUTPUT_CHARS:]}\n```"
        )
    if dispute.strip():
        parts.append(
            OBJECTION_MARK + "\nYou judged these tests a violation before. The model that wrote the code "
            "did not change the code to match them; it says the tests are wrong:\n"
            + dispute.strip()[:DISPUTE_CHARS]
            + "\nJudge each test again against the user's words and what they clearly imply. The objection may "
            "be right or wrong."
        )
        for n, why in sorted((kept_before or {}).items()):
            parts.append(
                f"You kept test {n} before, against an earlier objection: {why}\nAnswer test_wrong for it only if "
                "this objection gives a reason from the user's words that the earlier one did not; otherwise keep "
                "it as a violation."
            )
    return "\n\n".join(parts)


def requirement_text(contract: Contract | None, rid: str) -> str:
    if contract is not None:
        for r in contract.requirements:
            if r.id == rid:
                return r.text
    return ""


DISPUTE_HINT = (
    "If the test itself expects something the user's request does not ask for, or rules out, do not change the code "
    "to match it and do not add it to the project's tests: call finish with status done and give your reason in "
    "`dispute`, quoting the request. The checker then looks at its test again."
)
HEARD_NOTE = (
    "The checker has already looked at an objection to this test in this run and kept it, for the reason above. "
    "Fix the code so it passes. If you are sure the test is wrong, finish without changing the code; the task then "
    "goes to another model, which can object again."
)


def for_next_run(feedback: str) -> str:
    """The logic check's feedback for the next run's handoff (ADR 0052). HEARD_NOTE is true only in the run whose
    objection was heard; a kept case then escalates at once, so its main reader is the next model, which can object
    again: it gets DISPUTE_HINT."""
    return feedback[: -len(HEARD_NOTE)] + DISPUTE_HINT if feedback.endswith(HEARD_NOTE) else feedback


def violation_feedback(
    contract: Contract | None,
    cases: list[CaseResult],
    kept: dict[int, str] | None = None,
    unheard: bool = False,
    heard: bool = False,
) -> str:
    """`kept`: the checker's reasons, by case number, for keeping cases the executor disputed; `unheard`: the
    objection could not be looked at (the call failed or gave no answer); `heard`: an objection to every case shown
    was already looked at in this run, so another one is not (ADR 0052)."""
    lines = [
        "The logic check found a case where the change breaks a requirement of the task. The project's checks "
        "passed, but this test, written by an independent checker from the user's request, fails."
    ]
    for c in cases[:FEEDBACK_CASES]:
        req = requirement_text(contract, c.test.requirement)
        lines.append(
            f"\nRequirement {c.test.requirement}: {req}\nCase: {c.test.idea}\n"
            f"Test (it was removed after the run; add it, or an equivalent test, to the project's own tests):\n"
            f"```\n{c.test.code[:CODE_CHARS]}\n```\nOutput:\n```\n{clean_command_output(c.output)[-OUTPUT_CHARS:]}\n```"
        )
        if kept is not None and c.n in kept:
            lines.append(
                "The checker looked at this test again with an objection and kept it: "
                + (kept.get(c.n) or "no reason given")
            )
    if unheard:
        lines.append("\nThe checker could not look at your objection this time; you can give it again.")
    lines.append("\nFix the code so this case behaves as the requirement says, run the test, then finish.")
    lines.append(HEARD_NOTE if heard else DISPUTE_HINT)
    return "\n".join(lines)


def summary_note(contract: Contract | None, passed: int, questions: list[str], partly: int = 0) -> str:
    parts = []
    if passed:
        parts.append(f"Logic check: {passed} independent test{'s' if passed != 1 else ''} passed.")
    if partly:
        parts.append(
            f"Logic check: {partly} independent test file{'s' if partly != 1 else ''} passed in part."
        )
    if contract is not None and contract.assumptions:
        parts.append("Assumed: " + "; ".join(contract.assumptions[:5]))
    if questions:
        parts.append("Open questions: " + "; ".join(questions[:4]))
    return "\n".join(parts)


# ---------------------------------------------------------------- the check
@dataclass
class LogicState:
    """One task's logic check across its rounds and runs (reset when the task is replanned)."""

    contract: Contract | None = None
    not_applicable: bool = False
    hunts: int = 0
    confirmed: list[CaseResult] = field(default_factory=list)  # violations found earlier, re-run first
    # ADR 0052: "run|case signature" for each case an objection was heard on (once per case and run), the cases set
    # aside after one, and why the checker kept a case against one (so a later objection is judged knowing that).
    heard: set[str] = field(default_factory=set)
    withdrawn: list[str] = field(default_factory=list)  # one line per case set aside, for notes
    set_aside: list[str] = field(default_factory=list)  # the cases set aside (test, reason), for later steps
    set_aside_sigs: set[str] = field(
        default_factory=set
    )  # their signatures: a later hunt may not bring them back
    objections: list[str] = field(default_factory=list)  # the objections that were upheld
    objectors: list[str] = field(default_factory=list)  # the models whose objection was upheld
    kept: dict[str, list[str]] = field(
        default_factory=dict
    )  # case signature -> the checker's reasons to keep it


@dataclass
class LogicResult:
    status: str  # skipped | passed | violation | insufficient
    stage: StageResult | None = None
    feedback: str = ""
    signature: str = ""
    note: str = ""  # for the task summary
    review_reason: str = ""  # insufficient: why a review is asked for
    review_context: str = ""  # ADR 0052: what the reviewer must know (the cases set aside and why)
    review_avoid: tuple[str, ...] = ()  # ADR 0052: models the review must not run on (the objectors)


def set_aside_text(state: LogicState) -> str:
    """The cases set aside after an objection, for the checker's later hunts and second looks (ADR 0052)."""
    return "\n".join(state.set_aside)


def set_aside_context(state: LogicState) -> str:
    """What a reviewer must know when its review replaces a test set aside after an objection (ADR 0052)."""
    if not state.set_aside:
        return ""
    parts = [
        "An independent checker wrote these tests from the user's words and first judged them violations. The "
        "coding model objected, and on a second look the checker set them aside:",
        set_aside_text(state),
    ]
    if state.objections:
        parts.append("The coding model's objection:\n" + "\n".join(f"- {o}" for o in state.objections))
    parts.append(
        "Check from the user's request and the earlier requests whether the change does what the user asked on "
        "these points. If the coding model was wrong, report it as a blocking issue."
    )
    return "\n\n".join(parts)


def mark_set_aside(result: LogicResult, state: LogicState) -> LogicResult:
    """ADR 0052: a case set aside after an objection is evidence gone, in the round it was set aside and every later
    one of the task (a review that blocked, a kept case fixed later, a check that could not run): unless the logic
    check found a violation, a review from another model family replaces it. Idempotent."""
    if not state.set_aside or result.status == "violation":
        return result
    result.review_reason = result.review_reason or WITHDRAWN_REVIEW
    result.review_context = set_aside_context(state)
    result.review_avoid = tuple(state.objectors)
    line = "Logic check: set aside after the coding model's objection: " + "; ".join(state.withdrawn[:4])
    if line not in result.note:
        result.note = f"{result.note}\n{line}".strip()
    return result


UtilityCall = Callable[..., Awaitable[tuple[Any, Any]]]


class LogicChecker:
    def __init__(
        self,
        *,
        settings: LogicCheckSettings,
        manager: SandboxManager,
        container: Any,
        root: str,
        cfg: VerifyConfig,
        verifier: Verifier,
        utility_call: UtilityCall,
    ) -> None:
        self.settings, self.manager, self.container, self.root, self.cfg = (
            settings,
            manager,
            container,
            root,
            cfg,
        )
        self.verifier, self.utility_call = verifier, utility_call
        self._lib_for: str | None = None  # the language `_lib` was found for
        self._lib: str | None = None

    @property
    def runner(self) -> FileRunner | None:
        """From the checks as they are now: the verifier may have detected new ones since this run began (ADR 0050)."""
        return runner_for(self.cfg)

    # -------------------------------------------------------------- entry point
    async def check(
        self,
        *,
        task_id: str,
        run_id: str | None,
        task_type: str,
        risk_tags: list[str],
        request: str,
        title: str,
        description: str,
        acceptance: list[str],
        checks: str,
        diff: str,
        state: LogicState,
        deep: bool,
        exclude: tuple[str, ...],
        earlier: str = "",
        dispute: str = "",
        objector: str = "",
    ) -> LogicResult:
        """`earlier`: the user's earlier requests in the session; `dispute`: the executor's objection to the cases
        confirmed earlier, from its `finish`; `objector`: the model that gave it (ADR 0052)."""
        result = await self._check(
            task_id=task_id,
            run_id=run_id,
            task_type=task_type,
            risk_tags=risk_tags,
            request=request,
            title=title,
            description=description,
            acceptance=acceptance,
            checks=checks,
            diff=diff,
            state=state,
            deep=deep,
            exclude=exclude,
            earlier=earlier,
            dispute=dispute,
            objector=objector,
        )
        return mark_set_aside(result, state)

    async def _check(
        self,
        *,
        task_id: str,
        run_id: str | None,
        task_type: str,
        risk_tags: list[str],
        request: str,
        title: str,
        description: str,
        acceptance: list[str],
        checks: str,
        diff: str,
        state: LogicState,
        deep: bool,
        exclude: tuple[str, ...],
        earlier: str,
        dispute: str,
        objector: str,
    ) -> LogicResult:
        reason = check_reason(self.settings, task_type, risk_tags, diff)
        if reason is None or state.not_applicable:
            return LogicResult("skipped")
        started = time.monotonic()
        role = "checker_deep" if deep else "checker"
        runner = self.runner  # read once: the checks can change between attempts (ADR 0050)

        if state.confirmed:
            if runner is None:
                return await self._insufficient(
                    task_id, run_id, started, "the cases it found earlier can no longer run", state.contract
                )
            # Cases the checker found earlier run again first: deterministic, no model call. They keep their
            # numbers, so the progress rules compare the same names (ADR 0052).
            await self.verifier.started(task_id, run_id, "logic")
            again = await self._run_cases(
                [c.test for c in state.confirmed], runner, [c.n for c in state.confirmed]
            )
            # Only a case that ran and failed is evidence; one that no longer runs (a renamed function, a timeout)
            # proves nothing either way (classify_run), and must not keep the task failing on the same signature.
            still = [c for c in again if c.status == "failed"]
            withdrawn: list[CaseResult] = []

            def heard_key(c: CaseResult) -> str:
                return f"{run_id or ''}|{case_signature(c.test)}"

            fresh = [c for c in still if heard_key(c) not in state.heard]
            if fresh and dispute.strip() and state.contract is not None:
                # ADR 0052: the executor left the code as it was and says the test is wrong. The checker looks
                # again, once per case and run, with the objection and with why it kept the case before, if it did.
                state.heard.update(heard_key(c) for c in fresh)
                reasons: dict[int, str] = {}
                before = {
                    c.n: "; ".join(state.kept[case_signature(c.test)][-2:])
                    for c in fresh
                    if case_signature(c.test) in state.kept
                }
                verdicts = await self._confirm(
                    role,
                    task_id,
                    request,
                    state.contract,
                    fresh,
                    exclude,
                    earlier=earlier,
                    dispute=dispute,
                    reasons=reasons,
                    set_aside=set_aside_text(state),
                    kept_before=before,
                )
                # A case the answer does not judge (the call failed, or a partial answer) was not looked at: it
                # stays, as it was confirmed once already, and the run can object to it again.
                unjudged = [c for c in fresh if c.n not in verdicts]
                state.heard.difference_update(heard_key(c) for c in unjudged)
                if not verdicts:
                    log.info("logic.dispute_unheard", task_id=task_id)
                    return await self._violation(
                        task_id, run_id, state, still, started, rerun=True, unheard=True
                    )

                def set_aside_now(c: CaseResult) -> bool:
                    # A case kept against an earlier objection goes only when the checker now calls the test
                    # wrong; "unclear" is not enough to undo a judgement made with an objection in front of it.
                    verdict = verdicts.get(c.n, "violation")
                    if case_signature(c.test) in state.kept:
                        return verdict == "test_wrong"
                    return verdict != "violation"

                withdrawn = [c for c in fresh if c.n in verdicts and set_aside_now(c)]
                gone = {case_signature(c.test) for c in withdrawn}
                state.confirmed = [c for c in state.confirmed if case_signature(c.test) not in gone]
                state.set_aside_sigs |= gone
                for c in withdrawn:
                    why = reasons.get(c.n) or verdicts[c.n]
                    state.withdrawn.append(f"{c.test.requirement or '?'}: {c.test.idea} ({why})")
                    state.set_aside.append(
                        f"- {c.test.requirement or '?'}: {c.test.idea}. The checker's reason: {why}\n"
                        f"```\n{c.test.code[:SET_ASIDE_CODE_CHARS]}\n```"
                    )
                if withdrawn:
                    state.objections.append(dispute.strip()[:DISPUTE_CHARS])
                    if objector and objector not in state.objectors:
                        state.objectors.append(objector)
                still = [c for c in still if c not in withdrawn]
                for c in fresh:
                    if c in still and c.n in verdicts:
                        state.kept.setdefault(case_signature(c.test), []).append(
                            (reasons.get(c.n) or "no reason given")[:KEPT_CHARS]
                        )
                log.info("logic.dispute_heard", task_id=task_id, withdrawn=len(withdrawn), kept=len(still))
            if still:
                # The checker's last reason for each case it kept against an objection, shown with the case.
                kept = {
                    c.n: state.kept[case_signature(c.test)][-1]
                    for c in still
                    if case_signature(c.test) in state.kept
                }
                return await self._violation(
                    task_id,
                    run_id,
                    state,
                    still,
                    started,
                    rerun=True,
                    kept=kept or None,
                    unheard=bool(dispute.strip()) and any(heard_key(c) not in state.heard for c in still),
                    heard=all(heard_key(c) in state.heard for c in still),
                )
            if any(c.status == "error" for c in again):
                return await self._insufficient(
                    task_id, run_id, started, "the cases it found earlier no longer run", state.contract
                )
            if withdrawn or state.hunts >= self.settings.max_hunts:
                n_passed = len(again) - len(withdrawn)
                excerpt = (
                    f"The {n_passed} case(s) the logic check found earlier now pass." if n_passed else ""
                )
                if withdrawn:
                    excerpt = (
                        f"{excerpt}\nThe checker set aside {len(withdrawn)} case(s) after the coding model's "
                        "objection:\n" + "\n".join(f"- {w}" for w in state.withdrawn[-len(withdrawn) :])
                    ).strip()
                stage = StageResult("logic", "passed", "logic check (earlier cases)", excerpt)
                stage.duration_ms = int((time.monotonic() - started) * 1000)
                await self.verifier.record(task_id, run_id, stage)
                return LogicResult("passed", stage, note=summary_note(state.contract, n_passed, []))

        if runner is None:
            return await self._insufficient(
                task_id, run_id, started, "no way is known to run a single test file in this project"
            )
        if state.contract is None:
            try:
                _, parsed = await self.utility_call(
                    role,
                    "logic_contract",
                    [
                        {
                            "role": "system",
                            "content": system_prompt(role, extra=self._extra("checker_contract", Contract)),
                        },
                        {
                            "role": "user",
                            "content": contract_message(request, title, description, acceptance, earlier),
                        },
                    ],
                    max_tokens=MAX_TOKENS,
                    schema=Contract,
                    task_id=task_id,
                    cacheable=True,
                    exclude=exclude,
                )
            except RunCancelled:
                raise
            except Exception as exc:
                log.warning("logic.contract_failed", error_type=type(exc).__name__)
                return await self._insufficient(
                    task_id, run_id, started, "the checker could not write a contract"
                )
            assert isinstance(parsed, Contract)
            if not parsed.testable or not parsed.requirements:
                state.not_applicable = True
                log.info("logic.not_applicable", task_id=task_id)
                return LogicResult("skipped")
            state.contract = parsed
        contract = state.contract

        await self.verifier.started(task_id, run_id, "logic")
        property_lib = await self.property_lib()
        sample = await self._sample_test(diff)
        system = system_prompt(role, extra=self._extra("checker_hunt", LogicHunt))
        try:
            _, hunt = await self.utility_call(
                role,
                "logic_hunt",
                [
                    {
                        "role": "system",
                        "content": system.replace("{max_tests}", str(self.settings.max_tests)),
                    },
                    {
                        "role": "user",
                        "content": hunt_message(
                            request,
                            contract,
                            diff,
                            checks,
                            runner,
                            property_lib,
                            sample,
                            earlier,
                            set_aside_text(state),
                        ),
                    },
                ],
                max_tokens=MAX_TOKENS,
                schema=LogicHunt,
                task_id=task_id,
                exclude=exclude,
            )
        except RunCancelled:
            raise
        except Exception as exc:
            log.warning("logic.hunt_failed", error_type=type(exc).__name__)
            return await self._insufficient(task_id, run_id, started, "the checker did not write tests")
        assert isinstance(hunt, LogicHunt)
        state.hunts += 1
        tests = hunt.tests[: self.settings.max_tests]
        if not tests:
            return await self._insufficient(task_id, run_id, started, "the checker wrote no tests", contract)
        if state.set_aside_sigs:
            # ADR 0052: a test set aside after an objection does not come back with a new hunt.
            again_aside = [t for t in tests if case_signature(t) in state.set_aside_sigs]
            if again_aside:
                log.info("logic.set_aside_dropped", task_id=task_id, dropped=len(again_aside))
                tests = [t for t in tests if case_signature(t) not in state.set_aside_sigs]
            if not tests:
                return await self._insufficient(
                    task_id, run_id, started, "the checker wrote only tests it had set aside", contract
                )
        cases = await self._run_cases(tests, runner)
        failed = [c for c in cases if c.status == "failed"]
        verdicts = (
            await self._confirm(
                role,
                task_id,
                request,
                contract,
                failed,
                exclude,
                earlier=earlier,
                set_aside=set_aside_text(state),
            )
            if failed
            else {}
        )
        violations = [c for c in failed if verdicts.get(c.n) == "violation"]
        if violations:
            return await self._violation(task_id, run_id, state, violations, started, cases=cases)
        questions = list(hunt.open_questions) + [
            f"{c.test.requirement}: {c.test.idea}"
            for c in failed
            if verdicts.get(c.n, "unclear") == "unclear"
        ]
        passed = [c for c in cases if c.status == "passed"]
        # ADR 0045: a file whose failure is no violation (a wrong test, an unclear requirement) still ran tests that
        # passed. They are evidence; without them a file covering every requirement left the check inconclusive,
        # and an inconclusive check asks for a review.
        partly = [c for c in failed if c.passed_tests > 0]
        if not passed and not partly:
            return await self._insufficient(
                task_id,
                run_id,
                started,
                "none of the checker's tests ran as valid tests",
                contract,
                cases,
                verdicts,
            )
        excerpt = self._excerpt(contract, cases, verdicts)
        stage = StageResult(
            "logic",
            "passed",
            f"logic check ({reason})",
            excerpt,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        await self.verifier.record(task_id, run_id, stage)
        return LogicResult("passed", stage, note=summary_note(contract, len(passed), questions, len(partly)))

    # -------------------------------------------------------------- steps
    @staticmethod
    def _extra(prompt: str, schema: type[Any]) -> str:
        return load(prompt) + "\n\n" + schema_block(schema)

    async def property_lib(self) -> str | None:
        """hypothesis or fast-check when the sandbox has it (Python: installed when missing and allowed)."""
        runner = self.runner
        language = runner.language if runner is not None else ""
        if self._lib_for == language:
            return self._lib
        lib: str | None = None
        if language == "python":
            probe = "python -c 'import hypothesis'"
            res = await self.manager.sh(self.container, probe, workdir=self.root, check=False, timeout_s=30)
            if res.exit_code != 0 and self.settings.install_property_lib:
                inst = await self.manager.sh(
                    self.container, "pip install -q hypothesis", workdir=self.root, check=False, timeout_s=180
                )
                if inst.exit_code == 0:
                    res = await self.manager.sh(
                        self.container, probe, workdir=self.root, check=False, timeout_s=30
                    )
            lib = "hypothesis" if res.exit_code == 0 else None
        elif runner is not None:
            res = await self.manager.sh(
                self.container,
                "node -e \"require.resolve('fast-check')\"",
                workdir=self.root,
                check=False,
                timeout_s=30,
            )
            lib = "fast-check" if res.exit_code == 0 else None
        self._lib_for, self._lib = language, lib
        return lib

    async def _sample_test(self, diff: str) -> str:
        """The head of one existing test file, so the checker imports the code the way the project does."""
        touched = [p for p in changed_paths(diff) if is_test_path(p)]
        path = touched[0] if touched else ""
        if not path:
            res = await self.manager.sh(
                self.container, "git ls-files", workdir=self.root, check=False, timeout_s=30
            )
            tests = [
                p
                for p in res.stdout.splitlines()
                if is_test_path(p) and PurePosixPath(p).suffix in SOURCE_EXT
            ]
            path = tests[0] if tests else ""
        if not path:
            return ""
        res = await self.manager.sh(
            self.container, f"head -n 60 -- {shlex.quote(path)}", workdir=self.root, check=False, timeout_s=30
        )
        return f"# {path}\n{res.stdout}"[:SAMPLE_CHARS] if res.exit_code == 0 else ""

    async def _dirs(self, tests: list[LogicTest]) -> set[str]:
        wanted = {str(PurePosixPath(t.path.strip().lstrip("/") or "x").parent) for t in tests}
        wanted |= {"tests", "test", "__tests__", "src"}
        wanted = {d for d in wanted if d not in {".", ""} and ".." not in PurePosixPath(d).parts}
        if not wanted:
            return set()
        script = " ".join(f"[ -d {shlex.quote(d)} ] && echo {shlex.quote(d)};" for d in sorted(wanted))
        res = await self.manager.sh(
            self.container, script + " true", workdir=self.root, check=False, timeout_s=30
        )
        return {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}

    async def _run_cases(
        self, tests: list[LogicTest], runner: FileRunner, numbers: list[int] | None = None
    ) -> list[CaseResult]:
        """`numbers`: the cases' numbers from the round that found them (default 1, 2, ...)."""
        token = secrets.token_hex(3)
        dirs = await self._dirs(tests)
        ns = numbers if numbers is not None and len(numbers) == len(tests) else list(range(1, len(tests) + 1))
        cases = [
            CaseResult(n, t, check_file_path(t.path, n, runner, dirs, token), "", "error")
            for n, t in zip(ns, tests, strict=True)
        ]
        try:
            await self.manager.put_files(
                self.container, self.root, {c.path: c.test.code.encode("utf-8") for c in cases}
            )
            for c in cases:
                c.command = runner.command(c.path)
                res, parsed = await self.verifier.run_tests(c.command, float(self.settings.test_timeout_s))
                c.status = classify_run(res.exit_code, res.timed_out, parsed, res.output)
                c.output = res.output
                c.passed_tests = int(parsed.get("passed") or 0)
        finally:
            paths = " ".join(shlex.quote(c.path) for c in cases)
            try:
                await self.manager.sh(
                    self.container, f"rm -f -- {paths}", workdir=self.root, check=False, timeout_s=30
                )
            except Exception as exc:  # the sandbox may be gone after a stop; nothing to clean then
                log.warning("logic.cleanup_failed", error_type=type(exc).__name__)
        return cases

    async def _confirm(
        self,
        role: str,
        task_id: str,
        request: str,
        contract: Contract,
        failed: list[CaseResult],
        exclude: tuple[str, ...],
        *,
        earlier: str = "",
        dispute: str = "",
        reasons: dict[int, str] | None = None,
        set_aside: str = "",
        kept_before: dict[int, str] | None = None,
    ) -> dict[int, str]:
        """Verdicts by case number; `reasons` (when given) gets the checker's reason for each."""
        try:
            _, parsed = await self.utility_call(
                role,
                "logic_confirm",
                [
                    {
                        "role": "system",
                        "content": system_prompt(role, extra=self._extra("checker_confirm", LogicReview)),
                    },
                    {
                        "role": "user",
                        "content": confirm_message(
                            request, contract, failed, earlier, dispute, set_aside, kept_before
                        ),
                    },
                ],
                max_tokens=2000,
                schema=LogicReview,
                task_id=task_id,
                exclude=exclude,
            )
        except RunCancelled:
            raise
        except Exception as exc:
            log.warning("logic.confirm_failed", error_type=type(exc).__name__)
            return {}
        assert isinstance(parsed, LogicReview)
        numbers = {c.n for c in failed}
        # A file with several failing tests can get one judgement per test under the file's number: a violation in
        # any of them is the file's verdict, so a test_wrong for another test cannot hide it (ADR 0045).
        verdicts: dict[int, str] = {}
        for j in parsed.judgements:
            if j.test in numbers and verdicts.get(j.test) != "violation":
                verdicts[j.test] = j.verdict
                if reasons is not None:
                    reasons[j.test] = j.reason
        return verdicts

    # -------------------------------------------------------------- results
    def _excerpt(self, contract: Contract | None, cases: list[CaseResult], verdicts: dict[int, str]) -> str:
        lines = ["Requirements:", contract_text(contract) if contract else "(none)", "", "Tests:"]
        for c in cases:
            status = c.status if c.status != "failed" else f"failed ({verdicts.get(c.n, 'unclear')})"
            if c.status == "failed" and c.passed_tests:
                status = status[:-1] + f"; {c.passed_tests} of its tests passed)"
            lines.append(f"- {case_name(c.n, c.test)}: {status}")
        return "\n".join(lines)

    async def _violation(
        self,
        task_id: str,
        run_id: str | None,
        state: LogicState,
        violations: list[CaseResult],
        started: float,
        *,
        cases: list[CaseResult] | None = None,
        rerun: bool = False,
        kept: dict[int, str] | None = None,
        unheard: bool = False,
        heard: bool = False,
    ) -> LogicResult:
        if not rerun:
            state.confirmed = violations
        sig = hashlib.sha1(
            "|".join(sorted(case_signature(c.test) for c in violations)).encode(), usedforsecurity=False
        ).hexdigest()
        out = clean_command_output(violations[0].output)[-OUTPUT_CHARS:]
        excerpt = (
            self._excerpt(state.contract, cases, {c.n: "violation" for c in violations}) + "\n\n" + out
            if cases
            else out
        )
        stage = StageResult(
            "logic",
            "failed",
            violations[0].command,
            excerpt[-6000:],
            [case_name(c.n, c.test) for c in violations],
            sig,
            int((time.monotonic() - started) * 1000),
        )
        await self.verifier.record(task_id, run_id, stage)
        return LogicResult(
            "violation",
            stage,
            feedback=violation_feedback(state.contract, violations, kept, unheard, heard),
            signature=sig,
        )

    async def _insufficient(
        self,
        task_id: str,
        run_id: str | None,
        started: float,
        why: str,
        contract: Contract | None = None,
        cases: list[CaseResult] | None = None,
        verdicts: dict[int, str] | None = None,
    ) -> LogicResult:
        excerpt = f"Not enough evidence: {why}."
        if cases:
            excerpt += "\n\n" + self._excerpt(contract, cases, verdicts or {})
        stage = StageResult(
            "logic", "skipped", "logic check", excerpt, duration_ms=int((time.monotonic() - started) * 1000)
        )
        await self.verifier.record(task_id, run_id, stage)
        review = self.settings.on_insufficient == "review"
        return LogicResult(
            "insufficient",
            stage,
            note=summary_note(contract, 0, []),
            review_reason=f"the logic check could not test the change ({why})" if review else "",
        )
