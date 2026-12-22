#!/usr/bin/env python3
"""File operations inside the sandbox (plan section 6). JSON request on stdin, JSON response on stdout.

One implementation of path checks, line endings and encodings for every caller (agent tools and the UI):
- paths are relative to `root` and must resolve inside it; symlinks that leave it are rejected
- nothing inside a .git directory is read, listed or written (protected_path)
- CRLF files stay CRLF after edits; a UTF-8 BOM is kept
- write/str_replace on an existing file require the sha256 the caller read (read-before-edit, unchanged-since-read)
- secret files (.env*, *.pem, id_rsa*, *.key) are refused unless allow_secrets is true

Request:  {"op": "read|read_raw|write|str_replace|list_dir|children|stat|hash|delete|snapshot", "root": "/abs/root", ...}
Response: {"ok": true, ...} or {"ok": false, "error": "code", "message": "..."}
"""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
from typing import Any

MAX_READ_BYTES = 5 * 1024 * 1024
MAX_RAW_BYTES = 1024 * 1024
MAX_WRITE_BYTES = 10 * 1024 * 1024
MAX_LINE_CHARS = 2000  # read shows at most this much of one line, then a marker (the agent refuses to write it back)
SECRET_PATTERNS = (".env", ".env.*", "*.pem", "id_rsa*", "*.key")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build", ".mypy_cache",
             ".pytest_cache", ".ruff_cache", ".tox", "target", ".gradle"}


class OpError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------- paths ----------

def resolve(root: str, rel: str, *, must_exist: bool = False) -> str:
    if not rel or "\x00" in rel:
        raise OpError("bad_path", "A path is required")
    root_real = os.path.realpath(root)
    candidate = rel if os.path.isabs(rel) else os.path.join(root_real, rel)
    full = os.path.realpath(candidate)
    if full != root_real and not full.startswith(root_real + os.sep):
        raise OpError("path_outside", f"Path is outside the project: {rel}")
    if must_exist and not os.path.exists(full):
        raise OpError("not_found", f"File not found: {rel}")
    return full


def relpath(root: str, full: str) -> str:
    return os.path.relpath(full, os.path.realpath(root)).replace(os.sep, "/")


def is_secret(path: str) -> bool:
    name = os.path.basename(path)
    return any(fnmatch.fnmatch(name, pat) for pat in SECRET_PATTERNS)


def in_git_dir(root: str, full: str) -> bool:
    parts = relpath(root, full).split("/")
    return ".git" in parts


def check_not_git(root: str, full: str) -> None:
    """Reads and listings stay out of .git too, not only writes: it holds the repository's internals."""
    if in_git_dir(root, full):
        raise OpError("protected_path", "Files inside .git are not shown")


# ---------- encoding and line endings ----------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def decode(data: bytes) -> tuple[str, dict[str, Any]]:
    """Return text with \\n line endings and the info needed to write it back identically."""
    bom = data.startswith(b"\xef\xbb\xbf")
    body = data[3:] if bom else data
    try:
        text = body.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        text = body.decode("latin-1")
        encoding = "latin-1"
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    eol = "\r\n" if crlf > lf else "\n"
    return text.replace("\r\n", "\n"), {"bom": bom, "encoding": encoding, "eol": eol}


def encode(text: str, info: dict[str, Any]) -> bytes:
    text = text.replace("\r\n", "\n")
    if info.get("eol") == "\r\n":
        text = text.replace("\n", "\r\n")
    data = text.encode(info.get("encoding", "utf-8"), errors="strict")
    return (b"\xef\xbb\xbf" + data) if info.get("bom") else data


def read_bytes(full: str, limit: int) -> bytes:
    size = os.path.getsize(full)
    if size > limit:
        raise OpError("too_large", f"File is too large ({size} bytes)")
    with open(full, "rb") as fh:
        return fh.read()


def write_atomic(full: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(full), exist_ok=True)
    mode = os.stat(full).st_mode & 0o7777 if os.path.exists(full) else None
    tmp = f"{full}.ca-tmp-{os.getpid()}"
    with open(tmp, "wb") as fh:
        fh.write(data)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, full)


def cut_line(line: str) -> str:
    """A line as read shows it: one longer than MAX_LINE_CHARS is cut and says so (never silently)."""
    if len(line) <= MAX_LINE_CHARS:
        return line
    return f"{line[:MAX_LINE_CHARS]} [... {len(line) - MAX_LINE_CHARS} more characters on this line]"


def small_diff(path: str, before: str, after: str, max_lines: int = 60) -> tuple[str, int, int]:
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), f"a/{path}", f"b/{path}", lineterm="", n=2))
    adds = sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++"))
    dels = sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---"))
    text = "\n".join(lines[:max_lines])
    if len(lines) > max_lines:
        text += f"\n[... {len(lines) - max_lines} more diff lines ...]"
    return text, adds, dels


# ---------- operations ----------

def op_read(req: dict[str, Any]) -> dict[str, Any]:
    root = req["root"]
    full = resolve(root, req["path"], must_exist=True)
    check_not_git(root, full)
    if os.path.isdir(full):
        raise OpError("is_directory", f"{req['path']} is a directory; use list_dir")
    if is_secret(full) and not req.get("allow_secrets"):
        raise OpError("secret_file", f"{req['path']} looks like a secret file and is not shown to the model")
    data = read_bytes(full, MAX_READ_BYTES)
    digest = sha256_bytes(data)
    if is_binary(data):
        return {"ok": True, "path": relpath(root, full), "binary": True, "sha256": digest, "size": len(data),
                "content": f"[binary file, {len(data)} bytes]", "total_lines": 0}
    text, _ = decode(data)
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    offset = max(int(req.get("offset", 1)), 1)
    limit = min(max(int(req.get("limit", 2000)), 1), 5000)
    window = lines[offset - 1: offset - 1 + limit]
    width = len(str(offset + len(window)))
    numbered = "\n".join(f"{str(offset + i).rjust(width)}\t{cut_line(ln)}" for i, ln in enumerate(window))
    end = offset - 1 + len(window)
    return {"ok": True, "path": relpath(root, full), "sha256": digest, "total_lines": len(lines),
            "offset": offset, "end": end, "truncated": end < len(lines), "content": numbered}


def op_read_raw(req: dict[str, Any]) -> dict[str, Any]:
    root = req["root"]
    full = resolve(root, req["path"], must_exist=True)
    check_not_git(root, full)
    if os.path.isdir(full):
        raise OpError("is_directory", "Path is a directory")
    size = os.path.getsize(full)
    limit = int(req.get("max_bytes", MAX_RAW_BYTES))
    if size > limit:
        return {"ok": True, "path": relpath(root, full), "too_large": True, "size": size}
    data = read_bytes(full, limit)
    if is_binary(data):
        return {"ok": True, "path": relpath(root, full), "binary": True, "size": size, "sha256": sha256_bytes(data)}
    text, info = decode(data)
    return {"ok": True, "path": relpath(root, full), "content": text, "size": size, "sha256": sha256_bytes(data),
            "eol": "crlf" if info["eol"] == "\r\n" else "lf"}


def _check_writable(root: str, full: str, rel: str, req: dict[str, Any]) -> None:
    if in_git_dir(root, full):
        raise OpError("protected_path", "Files inside .git cannot be edited")
    if is_secret(full) and not req.get("allow_secrets"):
        raise OpError("secret_file", f"{rel} looks like a secret file; editing it needs the user's permission")


def op_write(req: dict[str, Any]) -> dict[str, Any]:
    root = req["root"]
    rel = req["path"]
    full = resolve(root, rel)
    _check_writable(root, full, rel, req)
    content = req.get("content")
    if not isinstance(content, str):
        raise OpError("bad_request", "content must be a string")
    if len(content.encode("utf-8", errors="replace")) > MAX_WRITE_BYTES:
        raise OpError("too_large", "Content is too large")
    if os.path.isdir(full):
        raise OpError("is_directory", f"{rel} is a directory")
    if os.path.exists(full):
        data = read_bytes(full, MAX_WRITE_BYTES)
        expected = req.get("expected_sha256")
        if not expected:
            raise OpError("not_read", f"{rel} exists. Read it first (read_file) before replacing it")
        if expected != sha256_bytes(data):
            raise OpError("stale", f"{rel} changed since it was read. Read it again")
        before, info = decode(data)
        new_data = encode(content, info)
        created = False
    else:
        before, info = "", {"bom": False, "encoding": "utf-8", "eol": "\n"}
        new_data = content.encode("utf-8")
        created = True
    write_atomic(full, new_data)
    diff, adds, dels = small_diff(relpath(root, full), before, content.replace("\r\n", "\n"))
    return {"ok": True, "path": relpath(root, full), "created": created, "sha256": sha256_bytes(new_data),
            "additions": adds, "deletions": dels, "diff": diff}


def op_str_replace(req: dict[str, Any]) -> dict[str, Any]:
    root = req["root"]
    rel = req["path"]
    full = resolve(root, rel, must_exist=True)
    _check_writable(root, full, rel, req)
    data = read_bytes(full, MAX_WRITE_BYTES)
    expected = req.get("expected_sha256")
    if not expected:
        raise OpError("not_read", f"Read {rel} first (read_file) before editing it")
    if expected != sha256_bytes(data):
        raise OpError("stale", f"{rel} changed since it was read. Read it again")
    if is_binary(data):
        raise OpError("binary", f"{rel} is a binary file")
    text, info = decode(data)
    old = str(req.get("old_str", "")).replace("\r\n", "\n")
    new = str(req.get("new_str", "")).replace("\r\n", "\n")
    if not old:
        raise OpError("bad_request", "old_str must not be empty")
    count = text.count(old)
    if count == 0:
        raise OpError("no_match", "old_str was not found. Copy it exactly from the file, including whitespace")
    if count > 1 and not req.get("replace_all"):
        raise OpError("not_unique", f"old_str matches {count} places. Add more context or set replace_all")
    after = text.replace(old, new) if req.get("replace_all") else text.replace(old, new, 1)
    new_data = encode(after, info)
    write_atomic(full, new_data)
    diff, adds, dels = small_diff(relpath(root, full), text, after)
    return {"ok": True, "path": relpath(root, full), "replacements": count if req.get("replace_all") else 1,
            "sha256": sha256_bytes(new_data), "additions": adds, "deletions": dels, "diff": diff}


def _git_files(root: str) -> list[str] | None:
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True, timeout=30, check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    files = [f for f in out.decode("utf-8", errors="replace").split("\x00") if f]
    return [f for f in files if os.path.lexists(os.path.join(root, f))]


def _walk_files(root: str) -> list[str]:
    result = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in filenames:
            if name == ".git":
                continue  # a worktree's or submodule's pointer file
            result.append(os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/"))
    return result


def op_list_dir(req: dict[str, Any]) -> dict[str, Any]:
    """Entries under `path` (ignored files excluded), as a flat sorted list with type, up to `depth` levels."""
    root = os.path.realpath(req["root"])
    base_full = resolve(root, req.get("path") or ".", must_exist=True)
    check_not_git(root, base_full)  # also covers `children` (the UI's file tree)
    base = relpath(root, base_full)
    base = "" if base == "." else base
    depth = max(1, min(int(req.get("depth", 2)), 10))
    max_entries = max(1, min(int(req.get("max_entries", 500)), 5000))
    files = _git_files(root)
    if files is None:
        files = _walk_files(root)
    entries: dict[str, str] = {}
    prefix = base + "/" if base else ""
    for f in files:
        if prefix and not f.startswith(prefix):
            continue
        rest = f[len(prefix):]
        parts = rest.split("/")
        for i in range(1, min(len(parts), depth) + 1):
            key = prefix + "/".join(parts[:i])
            entries.setdefault(key, "file" if i == len(parts) else "dir")
    items = sorted(entries.items(), key=lambda kv: kv[0])
    truncated = len(items) > max_entries
    items = items[:max_entries]
    return {"ok": True, "path": base or ".", "entries": [{"path": p, "type": t} for p, t in items],
            "truncated": truncated, "total": len(entries)}


def op_children(req: dict[str, Any]) -> dict[str, Any]:
    """Direct children of a directory (lazy tree for the UI)."""
    root = os.path.realpath(req["root"])
    listing = op_list_dir({"root": root, "path": req.get("path") or ".", "depth": 1, "max_entries": 5000})
    children = []
    for e in listing["entries"]:
        full = os.path.join(root, e["path"])
        size = os.path.getsize(full) if e["type"] == "file" and os.path.exists(full) else None
        children.append({**e, "name": e["path"].rsplit("/", 1)[-1], "size": size})
    children.sort(key=lambda c: (c["type"] != "dir", c["name"].lower()))
    return {"ok": True, "path": listing["path"], "children": children, "truncated": listing["truncated"]}


def op_stat(req: dict[str, Any]) -> dict[str, Any]:
    root = req["root"]
    full = resolve(root, req["path"])
    if not os.path.exists(full):
        return {"ok": True, "path": req["path"], "exists": False}
    if os.path.isdir(full):
        return {"ok": True, "path": relpath(root, full), "exists": True, "type": "dir"}
    size = os.path.getsize(full)
    digest = sha256_bytes(read_bytes(full, MAX_WRITE_BYTES)) if size <= MAX_WRITE_BYTES else None
    return {"ok": True, "path": relpath(root, full), "exists": True, "type": "file", "size": size, "sha256": digest}


def op_delete(req: dict[str, Any]) -> dict[str, Any]:
    root = req["root"]
    rel = req["path"]
    full = resolve(root, rel, must_exist=True)
    _check_writable(root, full, rel, req)
    if os.path.isdir(full):
        raise OpError("is_directory", "Only files can be deleted with this operation")
    os.remove(full)
    return {"ok": True, "path": relpath(root, full), "deleted": True}


_TEST_FILE_HINTS = ("test_", "_test.py", ".test.", ".spec.", "_spec.rb", "Test.java", "_test.go")


def _small_text(full: str, limit: int = 256 * 1024) -> str | None:
    if not os.path.isfile(full):
        return None
    data = read_bytes(full, limit)
    return data.decode("utf-8", errors="replace")


def _is_py_test(rel: str) -> bool:
    """A file pytest would collect (test_*.py, *_test.py), or a .py file under a top-level tests/ or test/ folder."""
    if not rel.endswith(".py"):
        return False
    name = rel.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py") or rel.split("/", 1)[0] in ("tests", "test")


def op_snapshot(req: dict[str, Any]) -> dict[str, Any]:
    """What verification-command detection needs (plan 5.10): root names, test presence, key config files."""
    root = os.path.realpath(req["root"])
    root_files = sorted(os.listdir(root))
    files = _git_files(root) or _walk_files(root)
    has_tests_dir = any(os.path.isdir(os.path.join(root, d)) for d in ("tests", "test", "__tests__", "spec"))
    has_test_files = any(
        any(h in f.rsplit("/", 1)[-1] for h in _TEST_FILE_HINTS) for f in files[:20000]
    )
    return {
        "ok": True,
        "root_files": root_files,
        "has_tests_dir": has_tests_dir,
        "has_test_files": has_test_files,
        "has_py_tests": any(_is_py_test(f) for f in files),  # all files: a cheap test, and tests/ sorts late
        "file_count": len(files),
        "package_json": _small_text(os.path.join(root, "package.json")),
        "pyproject": _small_text(os.path.join(root, "pyproject.toml")),
        "agent_yaml": _small_text(os.path.join(root, ".agent", "agent.yaml")),
    }


OPS = {
    "snapshot": op_snapshot,
    "read": op_read,
    "read_raw": op_read_raw,
    "write": op_write,
    "str_replace": op_str_replace,
    "list_dir": op_list_dir,
    "children": op_children,
    "stat": op_stat,
    "hash": op_stat,
    "delete": op_delete,
}


def handle(req: dict[str, Any]) -> dict[str, Any]:
    op = OPS.get(str(req.get("op")))
    if op is None:
        return {"ok": False, "error": "bad_op", "message": f"Unknown op {req.get('op')!r}"}
    if not isinstance(req.get("root"), str) or not os.path.isdir(req["root"]):
        return {"ok": False, "error": "bad_root", "message": "root must be an existing directory"}
    try:
        return op(req)
    except OpError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    except (OSError, UnicodeError, ValueError) as exc:
        return {"ok": False, "error": "io_error", "message": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    try:
        req = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "error": "bad_json", "message": str(exc)}))
        return 0
    print(json.dumps(handle(req), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
