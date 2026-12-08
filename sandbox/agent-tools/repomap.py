#!/usr/bin/env python3
"""Repo map from universal-ctags symbols (plan section 5.6, tool `repo_map`).

stdin JSON: {"root": "/abs/root", "paths": ["src/a.py", ...] | null, "priority": ["files named in task"], "max_tokens": 2000}
stdout JSON: {"ok": true, "map": "text", "files": N, "symbols": M, "truncated": bool}

Ranking: files named in `priority` (or under `paths`) first, then larger and more recently changed files.
Output is cut at about max_tokens * 4 characters.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

SOURCE_EXT = {
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".rb", ".php",
    ".cs", ".c", ".h", ".cpp", ".hpp", ".cc", ".swift", ".scala", ".sql", ".vue", ".svelte",
}
KINDS = {"class", "function", "method", "member", "interface", "struct", "enum", "type", "typedef", "trait",
         "module", "namespace", "constant", "component", "alias"}
MAX_FILES = 2000


def list_files(root: str) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True, timeout=30, check=True,
        ).stdout.decode("utf-8", errors="replace")
        files = [f for f in out.split("\x00") if f]
    except (subprocess.SubprocessError, OSError):
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in {"node_modules", "venv", "dist", "build"}]
            files += [os.path.relpath(os.path.join(dirpath, n), root) for n in filenames]
    return [f for f in files if os.path.splitext(f)[1].lower() in SOURCE_EXT and os.path.isfile(os.path.join(root, f))]


def ctags(root: str, files: list[str]) -> list[dict[str, Any]]:
    if not files:
        return []
    proc = subprocess.run(
        ["ctags", "--output-format=json", "--fields=+nKS", "--extras=-F", "-f", "-", "-L", "-"],
        input="\n".join(files).encode(), cwd=root, capture_output=True, timeout=120, check=False,
    )
    tags = []
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        try:
            t = json.loads(line)
        except json.JSONDecodeError:
            continue
        if t.get("_type") == "tag" and str(t.get("kind", "")).lower() in KINDS:
            tags.append(t)
    return tags


def build_map(req: dict[str, Any]) -> dict[str, Any]:
    root = os.path.realpath(req["root"])
    max_chars = max(200, int(req.get("max_tokens", 2000)) * 4)
    files = list_files(root)
    paths = [p.rstrip("/") for p in (req.get("paths") or []) if p]
    if paths:
        files = [f for f in files if any(f == p or f.startswith(p + "/") for p in paths)]
    priority = {p.strip("/") for p in (req.get("priority") or [])}

    def score(f: str) -> tuple[int, float]:
        full = os.path.join(root, f)
        st = os.stat(full)
        return (0 if f in priority else 1, -(st.st_size ** 0.5) - st.st_mtime / 1e7)

    files.sort(key=score)
    files = files[:MAX_FILES]
    tags = ctags(root, files)
    by_file: dict[str, list[dict[str, Any]]] = {}
    for t in tags:
        by_file.setdefault(t["path"], []).append(t)

    out: list[str] = []
    used = 0
    truncated = False
    shown = 0
    for f in files:
        syms = sorted(by_file.get(f, []), key=lambda t: t.get("line", 0))
        if not syms:
            continue
        block = [f + ":"]
        for t in syms[:40]:
            scope = f"{t['scope']}." if t.get("scope") and t.get("kind") in {"method", "member"} else ""
            sig = t.get("signature", "")
            block.append(f"  {t.get('kind')} {scope}{t['name']}{sig[:80]} (L{t.get('line')})")
        if len(syms) > 40:
            block.append(f"  ... {len(syms) - 40} more symbols")
        text = "\n".join(block)
        if used + len(text) + 1 > max_chars:
            truncated = True
            break
        out.append(text)
        used += len(text) + 1
        shown += 1
    return {"ok": True, "map": "\n".join(out) or "(no symbols found)", "files": shown, "symbols": len(tags),
            "truncated": truncated}


def main() -> int:
    try:
        req = json.loads(sys.stdin.read() or "{}")
        if not os.path.isdir(req.get("root", "")):
            raise ValueError("root must be an existing directory")
        print(json.dumps(build_map(req)))
    except Exception as exc:  # report, never crash the caller
        print(json.dumps({"ok": False, "error": "repomap_failed", "message": f"{type(exc).__name__}: {exc}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
