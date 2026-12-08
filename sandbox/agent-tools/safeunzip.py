#!/usr/bin/env python3
"""Safe zip extraction inside the sandbox: safeunzip.py <zip> <dest>.

- rejects absolute paths, `..` segments and symlink entries (zip-slip)
- skips .git, node_modules, virtual environments and build caches
- caps the total uncompressed size (MAX_TOTAL_MB, default 2048) and the entry count (100000)
- if every entry sits under one top-level folder (as GitHub archives do), that folder is stripped
Prints a JSON summary on stdout; exit code 1 on error.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import zipfile

SKIP_PARTS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", ".mypy_cache", ".pytest_cache",
              ".ruff_cache", ".tox", "__MACOSX"}
MAX_ENTRIES = 100_000


def fail(code: str, message: str) -> int:
    print(json.dumps({"ok": False, "error": code, "message": message}))
    return 1


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return fail("usage", "usage: safeunzip.py <zip> <dest>")
    src, dest = argv[1], argv[2]
    max_total = int(os.environ.get("MAX_TOTAL_MB", "2048")) * 1024 * 1024
    try:
        zf = zipfile.ZipFile(src)
    except (zipfile.BadZipFile, OSError) as exc:
        return fail("bad_zip", f"Not a valid zip file: {exc}")
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            return fail("too_many_files", f"The zip has more than {MAX_ENTRIES} entries")
        names = [i.filename.replace("\\", "/") for i in infos]
        tops = {n.split("/", 1)[0] for n in names if n.strip("/")}
        strip = len(tops) == 1 and all("/" in n or n.endswith("/") for n in names if n.strip("/"))
        total = 0
        extracted = 0
        skipped = 0
        os.makedirs(dest, exist_ok=True)
        dest_real = os.path.realpath(dest)
        for info, name in zip(infos, names, strict=True):
            if strip:
                name = name.split("/", 1)[1] if "/" in name else ""
            if not name or name.endswith("/") and not name.strip("/"):
                continue
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
                return fail("unsafe_path", f"Unsafe path in zip: {info.filename}")
            if any(p in SKIP_PARTS for p in parts):
                skipped += 1
                continue
            mode = (info.external_attr >> 16) & 0o177777
            if stat.S_ISLNK(mode):
                return fail("symlink", f"Symlinks are not allowed in uploads: {info.filename}")
            target = os.path.realpath(os.path.join(dest_real, *parts))
            if target != dest_real and not target.startswith(dest_real + os.sep):
                return fail("unsafe_path", f"Unsafe path in zip: {info.filename}")
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            total += info.file_size
            if total > max_total:
                return fail("too_large", "The unpacked project is too large")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src_fh, open(target, "wb") as out:
                shutil.copyfileobj(src_fh, out, 1024 * 1024)
            if mode & 0o111:
                os.chmod(target, 0o755)
            extracted += 1
    print(json.dumps({"ok": True, "files": extracted, "skipped": skipped, "bytes": total, "stripped_top": strip}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
