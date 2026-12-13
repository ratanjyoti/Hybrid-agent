#!/usr/bin/env python3
"""Repository scan for the intake (ADR 0029). No model is called.

The worker runs this file inside the session sandbox as `python3 -c <source>`: standard library only, so the sandbox
image needs no change. It sends one JSON request on stdin and reads one JSON reply on stdout.

Request, op "scan":
  {"op": "scan", "root": "/abs/worktree", "terms": ["login", "SessionStore"], "paths": ["app/auth.py"],
   "skip": [".env*", "*.pem"], "max_candidates": 20, "max_importers": 8, "excerpt_files": 4, "excerpt_chars": 18000}
Reply:
  {"ok": true, "files_total": 412, "source_files": 310, "top_dirs": {"app": 120, ".": 4},
   "named_files": ["app/auth.py"], "missing_paths": ["app/oauth.py"],
   "candidates": [{"path": "app/auth.py", "score": 17.5, "hits": {"login": 4}, "name_terms": ["auth"], "lines": 210,
                   "importers": ["app/main.py"], "importer_count": 5, "named": true}],
   "excerpts": [{"path": "app/auth.py", "lines": 210, "text": "    1\\timport ..."}]}
Request, op "exists": {"op": "exists", "root": ..., "paths": [...]} -> {"ok": true, "files": [...], "dirs": [...]}

A term matches at the start of a word or of a camelCase part, in any case: "login" matches login_user, userLogin and
LoginForm, not blogin. Spaces, "_" and "-" inside a term match any of them or nothing ("dark mode" matches darkMode).
Importers come from import lines, matched by module name, so they are approximate.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
from typing import Any

CODE_EXT = {
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs",
    ".c", ".h", ".cpp", ".hpp", ".cc", ".swift", ".scala", ".sql", ".vue", ".svelte",
}  # fmt: skip
TEXT_EXT = CODE_EXT | {
    ".html", ".css", ".scss", ".less", ".md", ".rst", ".txt", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg",
    ".sh", ".graphql", ".prisma", ".proto", ".tf", ".j2", ".jinja", ".ejs", ".hbs",
}  # fmt: skip
TEXT_NAMES = {"Dockerfile", "Makefile", "Procfile"}
# `.agent` holds the planner's SPEC.md and PLAN.md: they name every term of an earlier request.
SKIP_DIRS = {
    "node_modules", ".git", "dist", "build", ".venv", "venv", "__pycache__", ".next", "coverage", "vendor",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", "target", ".idea", ".vscode", ".agent",
}  # fmt: skip
SKIP_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock", "Cargo.lock", "composer.lock",
    "Gemfile.lock",
}  # fmt: skip
MAX_FILES = 6000
MAX_FILE_BYTES = 300_000
MAX_TOTAL_BYTES = 60_000_000
MAX_HITS = 50  # matches counted per term and file
SMALL_FILE_LINES = 160  # a file this short is shown whole in an excerpt
HEAD_LINES = 30  # otherwise its head (imports, class line) ...
MATCH_BEFORE, MATCH_AFTER = 10, 16  # ... and windows around its first matches
MAX_WINDOWS = 6
MAX_LINE_CHARS = 300

_TEST = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$")
_PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+\(?([^\n#)]*)", re.M)
_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+(?:[ \t]*,[ \t]*[\w.]+)*)", re.M)
_JS_SPEC = re.compile(
    r"""(?:\bfrom[ \t]*|\brequire\([ \t]*|\bimport\([ \t]*|^[ \t]*import[ \t]+)['"]([^'"\n]+)['"]""", re.M
)
_JS_EXT = re.compile(r"\.(js|jsx|ts|tsx|mjs|cjs|vue|svelte|json)$")


def is_test(path: str) -> bool:
    return bool(_TEST.search(path))


def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def _wanted(path: str, skip: list[str]) -> bool:
    parts = path.split("/")
    name = parts[-1]
    if (
        any(p in SKIP_DIRS for p in parts[:-1])
        or name in SKIP_NAMES
        or ".min." in name
        or name.endswith(".map")
    ):
        return False
    if any(fnmatch.fnmatch(name, g) for g in skip):
        return False
    return _ext(path) in TEXT_EXT or name in TEXT_NAMES


def list_files(root: str, skip: list[str]) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True,
            timeout=30,
            check=True,
        ).stdout.decode("utf-8", errors="replace")
        files = [f for f in out.split("\x00") if f]
    except (subprocess.SubprocessError, OSError):
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            rel = os.path.relpath(dirpath, root)
            files += [n if rel == "." else f"{rel}/{n}" for n in sorted(filenames)]
    files = [f.replace(os.sep, "/") for f in files]
    return [f for f in files if _wanted(f, skip) and os.path.isfile(os.path.join(root, f))][:MAX_FILES]


def term_rx(term: str) -> re.Pattern[str]:
    parts = [p for p in re.split(r"[\s_\-]+", term) if p]
    body = r"[\s_\-]?".join(re.escape(p) for p in parts)
    return re.compile(r"(?:(?<![A-Za-z0-9])|(?<=[a-z0-9])(?=[A-Z]))(?i:" + body + ")")


def _term_parts(term: str) -> list[str]:
    return [p.lower() for p in re.split(r"[\s_\-]+", term) if p]


def _read(root: str, path: str) -> str | None:
    try:
        full = os.path.join(root, path)
        if os.path.getsize(full) > MAX_FILE_BYTES:
            return None
        with open(full, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    if b"\x00" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


def import_refs(text: str, ext: str) -> set[str]:
    """Module references in a file's import lines: dotted Python names (`app.api.auth`, `.auth`) or JS specifiers."""
    refs: set[str] = set()
    if ext in {".py", ".pyi"}:
        for m in _PY_FROM.finditer(text):
            mod = m.group(1)
            refs.add(mod)
            for name in m.group(2).split(","):
                name = name.strip().split(" as ")[0].strip()
                if re.fullmatch(r"\w+", name):
                    refs.add(mod + name if mod.endswith(".") else f"{mod}.{name}")
        for m in _PY_IMPORT.finditer(text):
            refs.update(n.strip() for n in m.group(1).split(",") if n.strip())
    elif ext in CODE_EXT:
        refs.update(m.group(1) for m in _JS_SPEC.finditer(text))
    return refs


def module_names(path: str) -> tuple[str, str]:
    """(name, dotted path) by which other files import `path`: `app/api/auth.py` -> ("auth", "app.api.auth")."""
    base = os.path.splitext(path)[0]
    parts = base.split("/")
    if parts[-1] in {"__init__", "index", "mod"} and len(parts) > 1:
        parts = parts[:-1]
    return parts[-1], ".".join(parts)


def ref_matches(ref: str, name: str, dotted: str) -> bool:
    is_js = "/" in ref or ref.startswith("@")
    tokens = [t for t in re.split(r"[./]", _JS_EXT.sub("", ref) if is_js else ref) if t]
    if not tokens or tokens[-1] != name:
        return False
    if is_js or ref.startswith(".") or "." not in ref:
        return True
    return dotted.endswith(ref) or ref.endswith(dotted)


def _numbered(lines: list[str], keep: list[int]) -> str:
    out: list[str] = []
    prev = -2
    for i in keep:
        if i != prev + 1 and out:
            out.append("  ...")
        out.append(f"{i + 1:>5}\t{lines[i][:MAX_LINE_CHARS]}")
        prev = i
    return "\n".join(out)


def excerpt(text: str, rxs: list[re.Pattern[str]], max_chars: int) -> str:
    """The whole file when it is short, else its head and windows around the first matches of the terms."""
    lines = text.splitlines()
    n = len(lines)
    if n <= SMALL_FILE_LINES:
        keep = list(range(n))
    else:
        found: list[int] = []
        for rx in rxs:  # the first match of each term, then further matches
            i = next((k for k, line in enumerate(lines) if rx.search(line)), None)
            if i is not None and i not in found:
                found.append(i)
        for k, line in enumerate(lines):
            if len(found) >= MAX_WINDOWS:
                break
            if k not in found and any(rx.search(line) for rx in rxs):
                found.append(k)
        wanted = set(range(min(HEAD_LINES, n)))
        for i in found[:MAX_WINDOWS]:
            wanted.update(range(max(0, i - MATCH_BEFORE), min(n, i + MATCH_AFTER)))
        keep = sorted(wanted)
    body = _numbered(lines, keep)
    if len(body) > max_chars:
        body = body[:max_chars].rsplit("\n", 1)[0] + "\n  [... cut]"
    return body


def _safe(root: str, path: str) -> str | None:
    rel = path.strip().replace("\\", "/").lstrip("/")
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel or ".." in rel.split("/"):
        return None
    real_root = os.path.realpath(root)
    full = os.path.realpath(os.path.join(real_root, rel))
    return rel if full == real_root or full.startswith(real_root + os.sep) else None


def scan(req: dict[str, Any]) -> dict[str, Any]:
    root = str(req["root"])
    skip = [str(g) for g in req.get("skip") or []]
    terms = [str(t) for t in req.get("terms") or [] if str(t).strip()]
    rxs = [(t, term_rx(t), _term_parts(t)) for t in terms]
    max_candidates = int(req.get("max_candidates") or 20)
    files = list_files(root, skip)

    named: list[str] = []
    missing: list[str] = []
    for p in req.get("paths") or []:
        rel = _safe(root, str(p))
        if rel is None or any(fnmatch.fnmatch(rel.rsplit("/", 1)[-1], g) for g in skip):
            continue
        if os.path.isfile(os.path.join(root, rel)):
            named.append(rel)
        elif not os.path.isdir(os.path.join(root, rel)):
            missing.append(rel)
    named = list(dict.fromkeys(named))

    top: dict[str, int] = {}
    texts: dict[str, str] = {}
    refs: dict[str, set[str]] = {}
    scored: list[dict[str, Any]] = []
    total = 0
    for path in files:
        head = path.split("/", 1)[0] if "/" in path else "."
        top[head] = top.get(head, 0) + 1
        if total > MAX_TOTAL_BYTES:
            continue
        text = _read(root, path)
        if text is None:
            continue
        total += len(text)
        ext = _ext(path)
        if ext in CODE_EXT:
            refs[path] = import_refs(text, ext)
        low = text.lower()
        hits: dict[str, int] = {}
        name_terms: list[str] = []
        for term, rx, parts in rxs:
            if rx.search(path):
                name_terms.append(term)
            if all(p in low for p in parts):
                n = len(rx.findall(text))
                if n:
                    hits[term] = min(n, MAX_HITS)
        is_named = path in named
        if not (hits or name_terms or is_named):
            continue
        texts[path] = text
        score = (
            3.0 * len(hits)
            + 5.0 * len(name_terms)
            + min(sum(hits.values()), 30) / 6
            + (20.0 if is_named else 0)
        )
        scored.append(
            {
                "path": path,
                "score": round(score, 2),
                "hits": hits,
                "name_terms": name_terms,
                "lines": text.count("\n") + 1,
                "importers": [],
                "importer_count": 0,
                "named": is_named,
            }
        )
    scored.sort(key=lambda c: (-c["score"], c["path"]))
    candidates = scored[:max_candidates]

    for cand in candidates[: int(req.get("max_importers") or 8)]:
        if _ext(cand["path"]) not in CODE_EXT:
            continue
        name, dotted = module_names(cand["path"])
        users = sorted(
            p for p, rs in refs.items() if p != cand["path"] and any(ref_matches(r, name, dotted) for r in rs)
        )
        cand["importers"], cand["importer_count"] = users[:10], len(users)

    excerpts: list[dict[str, Any]] = []
    want = int(req.get("excerpt_files") or 0)
    if want > 0:
        budget = int(req.get("excerpt_chars") or 18000)
        ranked = [c["path"] for c in candidates]
        order = [*named, *[p for p in ranked if not is_test(p)], *[p for p in ranked if is_test(p)]]
        chosen: list[str] = []
        tests = 0
        for p in dict.fromkeys(order):
            if len(chosen) >= want:
                break
            if is_test(p) and p not in named:
                if tests:
                    continue
                tests += 1
            chosen.append(p)
        per_file = max(2500, budget // max(1, len(chosen)))
        used = 0
        for p in chosen:
            text = texts.get(p) or _read(root, p)
            if text is None or used >= budget:
                continue
            body = excerpt(text, [rx for _, rx, _ in rxs], min(per_file, budget - used))
            used += len(body)
            excerpts.append({"path": p, "lines": text.count("\n") + 1, "text": body})

    return {
        "ok": True,
        "files_total": len(files),
        "source_files": sum(1 for f in files if _ext(f) in CODE_EXT),
        "top_dirs": dict(sorted(top.items(), key=lambda kv: (-kv[1], kv[0]))[:12]),
        "named_files": named,
        "missing_paths": missing,
        "candidates": candidates,
        "excerpts": excerpts,
    }


def exists(req: dict[str, Any]) -> dict[str, Any]:
    root = str(req["root"])
    files: list[str] = []
    dirs: list[str] = []
    for p in req.get("paths") or []:
        rel = _safe(root, str(p))
        if rel is None:
            continue
        if os.path.isfile(os.path.join(root, rel)):
            files.append(rel)
        elif os.path.isdir(os.path.join(root, rel)):
            dirs.append(rel)
    return {"ok": True, "files": files, "dirs": dirs}


def main() -> int:
    try:
        req = json.loads(sys.stdin.read() or "{}")
        out = exists(req) if req.get("op") == "exists" else scan(req)
    except Exception as exc:  # report, never crash: the intake falls back to the message alone
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}
    sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
