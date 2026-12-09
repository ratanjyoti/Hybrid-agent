"""Error signatures (plan 5.10): a stable fingerprint of a verifier failure.

sha1 of the normalised failure: the failing test ids (sorted), the top exception type and the first application stack
frame (file and function, no line number), with paths, line numbers, hex addresses, timestamps and temp directories
removed. Two failures with the same cause get the same signature even when line numbers or temp paths differ.
"""

from __future__ import annotations

import hashlib
import re

_EXC_LINE = re.compile(
    r"^\s*(?:E\s+)?([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Failure|Warning))\b", re.M
)
_JS_EXC = re.compile(r"^\s*([A-Z]\w*Error)(?::|\s)", re.M)
_PY_FRAME = re.compile(r'File "([^"]+)", line \d+, in (\S+)')
_PYTEST_FRAME = re.compile(r"^([\w./\\-]+\.py):\d+: in (\S+)", re.M)
_JS_FRAME = re.compile(r"at (?:(\S+) )?\(?([\w./\\@-]+\.(?:[cm]?[jt]sx?)):\d+:\d+\)?")
_LIBRARY = re.compile(
    r"(site-packages|dist-packages|node_modules|/usr/lib/|/usr/local/lib/|<frozen |importlib)"
)

_TEMP = re.compile(r"(/tmp|/var/folders|/private/var)/[^\s:'\"]*")
_HEX = re.compile(r"0x[0-9a-fA-F]+")
_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?|\d{2}:\d{2}:\d{2}(?:\.\d+)?"
)
_LINE_NO = re.compile(r"(?<=[:(])\d+(?=[:)\s,]|$)|\bline \d+")
_DURATION = re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|s|sec|seconds)\b")
_NUM = re.compile(r"\b\d{3,}\b")
_WORKTREE = re.compile(r"/workspace/[^\s/]+/[^\s/]+/")


def normalise(text: str) -> str:
    """Remove the parts of an error text that change between identical failures."""
    out = _WORKTREE.sub("", text)
    out = _TEMP.sub("<tmp>", out)
    out = _HEX.sub("<hex>", out)
    out = _TIME.sub("<time>", out)
    out = _DURATION.sub("<dur>", out)
    out = _LINE_NO.sub("", out)
    out = _NUM.sub("<n>", out)
    return " ".join(out.split())


def _base(path: str) -> str:
    path = path.replace("\\", "/")
    path = _WORKTREE.sub("", path)
    return path.lstrip("./")


def top_exception(output: str) -> str:
    """The exception type nearest the end of the output (the one that ended the run)."""
    found = _EXC_LINE.findall(output) or _JS_EXC.findall(output)
    return found[-1].rsplit(".", 1)[-1] if found else ""


def first_app_frame(output: str) -> str:
    """The first stack frame in application code: `path::function` (no line number)."""
    for path, func in _PY_FRAME.findall(output):
        if not _LIBRARY.search(path):
            return f"{_base(path)}::{func}"
    for path, func in _PYTEST_FRAME.findall(output):
        if not _LIBRARY.search(path):
            return f"{_base(path)}::{func}"
    for func, path in _JS_FRAME.findall(output):
        if not _LIBRARY.search(path):
            return f"{_base(path)}::{func or '<anonymous>'}"
    return ""


_EXC_FAMILY = {
    "AssertionError": "assertion",
    "AssertionFailure": "assertion",
    "ImportError": "import",
    "ModuleNotFoundError": "import",
    "SyntaxError": "syntax",
    "IndentationError": "syntax",
    "TabError": "syntax",
    "TypeError": "type",
    "AttributeError": "type",
    "NameError": "name",
    "ReferenceError": "name",
    "KeyError": "lookup",
    "IndexError": "lookup",
    "ValueError": "value",
    "RangeError": "value",
    "TimeoutError": "timeout",
}
_ERROR_LINE = re.compile(
    r"^\s*(?:E\s+)?(?:[A-Za-z_][\w.]*(?:Error|Exception|Failure)\b.*|error[:\s].*|FAILED .*|.*\berror TS\d+.*)$",
    re.M | re.I,
)
CORE_LINES = 8


def exception_family(output: str) -> str:
    """A coarse class of the failure (assertion, import, syntax ...) so that changing details still match."""
    exc = top_exception(output)
    if not exc:
        return ""
    return _EXC_FAMILY.get(exc, exc.lower())


def error_core(stage: str, failing_tests: list[str], output: str) -> str:
    """The few normalised lines that say what went wrong, for similarity checks (not the whole log)."""
    lines = [normalise(m.group(0)) for m in _ERROR_LINE.finditer(output)]
    seen: list[str] = []
    for ln in lines:
        if ln and ln not in seen:
            seen.append(ln)
    head = [f"stage {stage}", "exception " + top_exception(output), "frame " + first_app_frame(output)]
    tests = sorted({t.strip() for t in failing_tests if t.strip()})[:20]
    if tests:
        head.append("tests " + " ".join(tests))
    body = seen[-CORE_LINES:] or [
        normalise(ln) for ln in output.strip().splitlines()[-CORE_LINES:] if ln.strip()
    ]
    return "\n".join(head + body)


def loose_signature(stage: str, output: str) -> str:
    """Stage + exception family + the file of the first application frame: the same kind of problem in the same
    place, even when the message, the failing test or the function differ."""
    frame = first_app_frame(output)
    file_ = frame.split("::", 1)[0] if frame else ""
    key = f"stage={stage}|family={exception_family(output)}|file={file_}"
    return hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()


def error_signature(stage: str, failing_tests: list[str], output: str) -> str:
    """sha1 of the normalised failure. Without tests, exception or frame, the last output lines stand in."""
    tests = sorted({t.strip() for t in failing_tests if t.strip()})
    exc = top_exception(output)
    frame = first_app_frame(output)
    parts = [f"stage={stage}", "tests=" + ",".join(tests), f"exc={exc}", f"frame={frame}"]
    if not tests and not exc and not frame:
        tail = [ln for ln in output.strip().splitlines() if ln.strip()][-5:]
        parts.append("tail=" + normalise("\n".join(tail)))
    return hashlib.sha1("|".join(parts).encode("utf-8"), usedforsecurity=False).hexdigest()
