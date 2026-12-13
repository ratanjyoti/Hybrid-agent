"""Secret files (plan section 12): hidden from the model and the file panel unless the session allows them.

The same patterns as `is_secret` in the sandbox's fileops.py, which decides for reads and edits inside the sandbox.
"""

from __future__ import annotations

import fnmatch
import posixpath

SECRET_PATTERNS = (".env", ".env.*", "*.pem", "id_rsa*", "*.key")
# ripgrep globs that leave secret files out of a folder search. ripgrep ignores globs for a file named on the command
# line, so a search of one file checks that file with is_secret first.
SECRET_GLOBS = ("!.env", "!.env.*", "!*.pem", "!id_rsa*", "!*.key")
# git pathspecs that leave secret files out of a diff, in every folder (`*` matches across `/` in a pathspec).
SECRET_PATHSPECS = (
    ":!:.env",
    ":!:*/.env",
    ":!:.env.*",
    ":!:*/.env.*",
    ":!:*.pem",
    ":!:id_rsa*",
    ":!:*/id_rsa*",
    ":!:*.key",
)


def is_secret(path: str) -> bool:
    name = posixpath.basename(path)
    return any(fnmatch.fnmatch(name, pat) for pat in SECRET_PATTERNS)
