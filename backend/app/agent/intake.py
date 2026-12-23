"""Repository-aware intake (ADR 0029): judge what a request will change from the code, not from its wording alone.

Stage 1, triage (`SessionTurn._triage`): the intake model (small) reads the message and the project header. It gives
    a first guess (`IntakeTriage`) and words to search the code for. It never sees the code.
Stage 2, scan (`scan_repo`): code, no model. One `python3` call in the sandbox (`repo_scan.py`) finds the files the
    request is about (by path, by content, and who imports them), the paths it names that do not exist yet, and the
    head and the matching lines of the best files.
Stage 3, analysis (`analyse`): the `intake_analyst` role, a cheap open model, reads the request, the first guess, the
    search results, a symbol map and those excerpts. It predicts the change (`IntakeAnalysis`): the files, the scope,
    how hard it is, its risks with evidence, and whether it needs a plan.
Rules (`finalize`): code checks the answer against the repository and records every change it makes: paths that do
    not exist, the file count, the spread over modules, risky paths, and the plan and type rules.

Code decides how deep to look (`analysis_needed`). A question stops after stage 1, and plan mode skips stages 2 and 3
(the planner reads the code itself). An empty repository, or a small, low-risk change in one place, skips stage 3.
Each stage falls back to the one before it, so a failed scan or analysis still leaves a usable answer.
"""

from __future__ import annotations

import asyncio
import json
import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from app.agent import repo_scan
from app.agent.context import REPOMAP
from app.agent.loop import RunCancelled, cancellable
from app.agent.repo_scan import CODE_EXT, is_test
from app.agent.schemas import AffectedFile, IntakeAnalysis, IntakeResult, IntakeTriage, RiskTag, schema_block
from app.agent.taskpack import code_terms
from app.core.logging import get_logger
from app.sandbox.secret_files import SECRET_PATTERNS, is_secret

if TYPE_CHECKING:
    from app.agent.runner import SandboxHandle
    from app.agent.session_turn import SessionTurn

log = get_logger(__name__)

ANALYSIS_ROLE = "intake_analyst"
ANALYSIS_KIND = "intake_analysis"
MAX_TERMS = 12
MIN_TERMS = 3  # fewer search terms from the triage: add words from the message
MAX_CANDIDATES = 20
MAX_IMPORTERS = 8  # candidates whose importers are looked up
EXCERPT_FILES = 4
EXCERPT_CHARS = 18_000  # about 4.5k tokens of code for the analyst
SHOWN_CANDIDATES = 15
MAP_FILES = 12
MAP_TOKENS = 700
ANALYSIS_MAX_TOKENS = 4000  # reasoning models spent 2000 on thinking before the JSON (live check 2026-12-13)
ANALYSIS_TOTAL_S = 150.0  # the whole of stage 3, model fallbacks included; then the turn goes on without it
SCAN_TIMEOUT_S = 60.0
MAX_AFFECTED = 40
NEW_PROJECT_FILES = 5  # a new project in a repository with fewer source files than this has no code to read
SMALL_TYPES = frozenset({"quick_edit", "bugfix", "docs"})
MODULE_SPREAD = 3  # changed code in this many modules is a cross-module change, whatever the model said
CONTAINER_DIRS = frozenset(
    {"src", "app", "apps", "lib", "libs", "pkg", "packages", "internal", "backend", "frontend", "server", "client",
     "services", "modules"}
)  # fmt: skip
UI_EXT = frozenset({".tsx", ".jsx", ".vue", ".svelte", ".html", ".css", ".scss", ".less"})
DOC_EXT = frozenset({".md", ".rst", ".txt", ".adoc"})

# Words that say nothing about where the code is. Domain words (login, todo, delete, page) stay.
_STOP_TEXT = """
    a an the and or but for with without from into onto than then that this these those there their them they what
    which where when while will would should could must can may might have has had not are was were been being all any
    each some only also just like make makes made need needs want wants please you your our its use used using now
    add adds added adding fix fixes fixed fixing implement implements implemented implementing support supports change
    changes changed changing improve improves improved improving refactor refactors rename renames new code codes file
    files function functions method methods class classes test tests testing bug bugs issue issues error errors
    feature features project projects app apps api endpoint endpoints data value values list item items thing things
    way work works working able currently current existing behaviour behavior logic correct correctly properly instead
    same other every more less after before still again does doesn don't dont isn't instead should shouldn't right
    wrong case cases help write writes written update updates updated updating get set
"""
STOPWORDS = frozenset(_STOP_TEXT.split())

_TAG = re.compile(r"\[[^\]\n]{1,80}\]")  # [fake:...] and similar tags
_URL = re.compile(r"https?://\S+")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,}")
_PATHLIKE = re.compile(r"[\w.-]*/[\w./-]*|[\w-]+\.[A-Za-z0-9]{1,5}")


def _phrase_rx(words: Iterable[str]) -> re.Pattern[str]:
    alts = [r"[\s_-]+".join(re.escape(p) for p in w.split()) for w in words]
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(alts) + r")(?![A-Za-z0-9])", re.I)


# Risk words in a request. They decide nothing alone: they make the analysis run, are shown to it as hints, and are
# added to the tags only when there was no analysis to judge them.
REQUEST_RISKS: dict[str, re.Pattern[str]] = {
    tag: _phrase_rx(words)
    for tag, words in {
        "auth": [
            "auth", "login", "logins", "sign in", "signin", "sign up", "signup", "logout", "password", "passwords",
            "authentication", "authenticate", "authorization", "authorize", "oauth", "jwt", "access token",
            "refresh token", "bearer token", "session token", "api key", "apikey", "permission", "permissions",
            "rbac", "2fa", "mfa", "sso",
        ],
        "crypto": [
            "encrypt", "encrypted", "encryption", "decrypt", "hashing", "bcrypt", "argon2", "hmac", "signing key",
            "digital signature", "certificate",
        ],
        "payments": ["payment", "payments", "checkout", "billing", "invoice", "invoices", "stripe", "paypal", "refund"],
        "migration": [
            "migration", "migrations", "migrate", "alembic", "schema change", "alter table", "add column",
            "rename column", "drop column", "database schema",
        ],
        "concurrency": [
            "concurrency", "concurrent", "race condition", "deadlock", "mutex", "thread safe", "threading",
        ],
        "public_api": [
            "public api", "breaking change", "backwards compatible", "backward compatible", "backwards compatibility",
            "deprecate", "deprecation", "sdk",
        ],
        "security": [
            "security", "vulnerability", "vulnerable", "xss", "csrf", "sql injection", "injection", "sanitize",
            "sanitise", "cors", "secret", "secrets", "exploit", "cve",
        ],
        "data_deletion": [
            "delete all", "purge", "wipe", "drop table", "truncate", "gdpr", "erase", "data retention",
            "delete account", "delete the account", "delete user", "delete users",
        ],
    }.items()
}  # fmt: skip


def _path_rx(names: str) -> re.Pattern[str]:
    return re.compile(r"(?:^|/)(?:" + names + r")(?:/|\.[A-Za-z0-9]+$|_[A-Za-z0-9_]+\.[A-Za-z0-9]+$)", re.I)


# Paths whose change carries the risk. Only strong names count: `Login.tsx` is a page, not the login logic. UI,
# test and doc files never add a risk by their path.
PATH_RISKS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "migration",
        re.compile(
            r"(?:^|/)(?:migrations?|alembic)/|(?:^|/)db/migrate/|(?:^|/)schema\.(?:prisma|sql)$", re.I
        ),
    ),
    (
        "auth",
        _path_rx(r"auth|authn|authz|authentication|authorization|permissions?|oauth|jwt|passwords?|login"),
    ),
    ("crypto", _path_rx(r"crypto|cryptography|encryption|cipher|signing|hashing")),
    ("payments", _path_rx(r"payments?|billing|checkout|stripe|invoices?")),
    ("security", _path_rx(r"security|csrf|sanitizers?|sanitisers?")),
)


# ---------------------------------------------------------------------- pure helpers
def request_risks(text: str) -> dict[str, str]:
    """Risk tag -> the word of the request that suggests it."""
    out: dict[str, str] = {}
    for tag, rx in REQUEST_RISKS.items():
        m = rx.search(text)
        if m:
            out[tag] = m.group(0)
    return out


def _ext(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


def is_doc(path: str) -> bool:
    return _ext(path) in DOC_EXT or path.split("/", 1)[0].lower() in {"docs", "doc"}


def path_risks(paths: Iterable[str]) -> dict[str, str]:
    """Risk tag -> evidence, for files the change will touch."""
    out: dict[str, str] = {}
    for p in paths:
        if _ext(p) in UI_EXT or is_test(p) or is_doc(p):
            continue
        for tag, rx in PATH_RISKS:
            if tag not in out and rx.search(p):
                out[tag] = f"the change touches {p}"
    return out


def module_of(path: str) -> str:
    """The module a file belongs to: its first folder that is not a container such as src/ or app/ (`app/api/x.py` ->
    `app/api`, `todo/models.py` -> `todo`, a top-level file -> `.`)."""
    out: list[str] = []
    for part in path.split("/")[:-1]:
        out.append(part)
        if part.lower() not in CONTAINER_DIRS:
            break
    return "/".join(out) or "."


def code_modules(paths: Iterable[str]) -> set[str]:
    return {module_of(p) for p in paths if _ext(p) in CODE_EXT and not is_test(p) and not is_doc(p)}


def normalize_path(path: str, root: str = "") -> str | None:
    """A model's path as a clean path relative to the project root, or None when it points outside the project."""
    p = path.strip().strip("`'\"").strip().replace("\\", "/")
    if root and p.startswith(root.rstrip("/") + "/"):
        p = p[len(root.rstrip("/")) + 1 :]
    p = p.lstrip("/")
    while p.startswith("./"):
        p = p[2:]
    p = p.rstrip("/")
    if not p or ".." in p.split("/") or "\x00" in p:
        return None
    return posixpath.normpath(p)


def clean_terms(raw: Iterable[str], keep: Iterable[str] = ()) -> list[str]:
    """Search terms: no generic words, no duplicates (any case), 3 to 60 characters, at most MAX_TERMS. A word in
    `keep` (a name the message writes as code, such as `add()`) stays even when it is a generic word."""
    out: list[str] = []
    seen: set[str] = set()
    names = {k.lower() for k in keep}
    for t in raw:
        t = re.sub(r"[^\w\s.-]", " ", t.strip().removesuffix("()"))
        t = " ".join(t.split()).strip(".-")
        key = t.lower()
        if not (3 <= len(t) <= 60) or not re.search(r"[A-Za-z]", t) or key in seen:
            continue
        if key in STOPWORDS and key not in names:
            continue
        seen.add(key)
        out.append(t)
    return out[:MAX_TERMS]


def expand_terms(raw: Iterable[str]) -> list[str]:
    """A term matches only where its words stand together, so a phrase such as "todo list handler" found nothing
    (live check 2026-12-13). A one-word term stays as it is ("X-API-Key", "push_bookmarks"). A two-word phrase stays
    too, since it can name an identifier ("deep merge" finds deepMerge), and also gives its words. Longer phrases give
    only their words. Dotted names also give their parts ("bookmarks.client" gives client). Order: whole terms
    first, then the words."""
    whole: list[str] = []
    words: list[str] = []
    for t in raw:
        t = t.strip()
        parts = t.split()
        if len(parts) == 1 or (len(parts) == 2 and all(re.fullmatch(r"[\w-]+", p) for p in parts)):
            whole.append(t)
        if len(parts) > 1 or "." in t:
            words.extend(w for w in re.split(r"[^\w-]+", t) if w)
    return [*whole, *words]


def message_words(text: str) -> list[str]:
    text = _URL.sub(" ", _TAG.sub(" ", text))
    return [w for w in _WORD.findall(text) if w.lower() not in STOPWORDS]


def search_inputs(triage: IntakeTriage, text: str, mentions: Iterable[str]) -> tuple[list[str], list[str]]:
    """(search terms, paths) for the scan: the triage's terms and the code names in the message (paths go apart),
    topped up with words from the message when there are too few."""
    plain = _URL.sub(" ", _TAG.sub(" ", text))
    paths, idents = code_terms(plain)
    named_by_triage = [t for t in triage.search_terms if _PATHLIKE.fullmatch(t.strip())]
    words = [t for t in triage.search_terms if t not in named_by_triage]
    terms = clean_terms([*idents, *expand_terms(words)], keep=idents)
    if len(terms) < MIN_TERMS:
        terms = clean_terms([*terms, *message_words(plain)], keep=idents)
    named = list(dict.fromkeys([*mentions, *paths, *(t.strip() for t in named_by_triage)]))
    return terms, named


def analysis_needed(
    triage: IntakeTriage, scan: RepoScan | None, *, setting: str, risks: dict[str, str], guessed: bool
) -> tuple[bool, str]:
    """(run the code analysis?, why not). `guessed`: the triage failed and its answer is only a default."""
    if setting == "off":
        return False, "the code analysis is turned off (INTAKE_ANALYSIS=off)"
    if scan is None:
        return False, "the code search failed"
    if scan.source_files == 0:
        return False, "the project has no source files yet"
    if setting == "always":
        return True, ""
    if triage.type == "new_project" and scan.source_files < NEW_PROJECT_FILES:
        return False, "a new project in an almost empty repository"
    small = (
        not guessed
        and triage.type in SMALL_TYPES
        and triage.est_files <= 1
        and not (triage.hard or triage.needs_plan or triage.risk_tags or risks)
    )
    if small and len(scan.candidates) <= 2 and all(c.importer_count <= 3 for c in scan.candidates):
        return False, "a small, low-risk change in one place"
    return True, ""


# ---------------------------------------------------------------------- stage 2: scan
@dataclass(frozen=True)
class Candidate:
    path: str
    score: float
    hits: dict[str, int] = field(default_factory=dict)
    name_terms: list[str] = field(default_factory=list)
    lines: int = 0
    importers: list[str] = field(default_factory=list)
    importer_count: int = 0
    named: bool = False


@dataclass(frozen=True)
class Excerpt:
    path: str
    lines: int
    text: str


@dataclass(frozen=True)
class RepoScan:
    terms: list[str]
    files_total: int = 0
    source_files: int = 0
    top_dirs: dict[str, int] = field(default_factory=dict)
    named_files: list[str] = field(default_factory=list)
    missing_paths: list[str] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    excerpts: list[Excerpt] = field(default_factory=list)

    @classmethod
    def from_reply(cls, terms: list[str], data: dict[str, Any]) -> RepoScan:
        return cls(
            terms=terms,
            files_total=int(data.get("files_total") or 0),
            source_files=int(data.get("source_files") or 0),
            top_dirs={str(k): int(v) for k, v in (data.get("top_dirs") or {}).items()},
            named_files=[str(p) for p in data.get("named_files") or []],
            missing_paths=[str(p) for p in data.get("missing_paths") or []],
            candidates=[
                Candidate(
                    path=str(c["path"]),
                    score=float(c.get("score") or 0),
                    hits={str(k): int(v) for k, v in (c.get("hits") or {}).items()},
                    name_terms=[str(t) for t in c.get("name_terms") or []],
                    lines=int(c.get("lines") or 0),
                    importers=[str(p) for p in c.get("importers") or []],
                    importer_count=int(c.get("importer_count") or 0),
                    named=bool(c.get("named")),
                )
                for c in data.get("candidates") or []
            ],
            excerpts=[
                Excerpt(str(e["path"]), int(e.get("lines") or 0), str(e.get("text") or ""))
                for e in data.get("excerpts") or []
            ],
        )


@cache
def scan_script() -> str:
    return Path(repo_scan.__file__).read_text(encoding="utf-8")


async def _sandbox_json(
    sandbox: SandboxHandle, cmd: list[str], request: dict[str, Any], timeout_s: float
) -> Any:
    res = await sandbox.manager.exec(
        sandbox.container, cmd, workdir=sandbox.root, stdin=json.dumps(request).encode(), timeout_s=timeout_s
    )
    return json.loads(res.stdout or "{}")


async def scan_repo(
    sandbox: SandboxHandle, terms: list[str], paths: list[str], cancel: asyncio.Event | None = None
) -> RepoScan | None:
    """Stage 2. None when the scan cannot run (the turn goes on with the triage)."""
    request = {
        "op": "scan",
        "root": sandbox.root,
        "terms": terms,
        "paths": paths,
        "skip": [] if sandbox.allow_secrets else list(SECRET_PATTERNS),
        "max_candidates": MAX_CANDIDATES,
        "max_importers": MAX_IMPORTERS,
        "excerpt_files": EXCERPT_FILES,
        "excerpt_chars": EXCERPT_CHARS,
    }
    try:
        call = _sandbox_json(sandbox, ["python3", "-c", scan_script()], request, SCAN_TIMEOUT_S)
        data = await (cancellable(call, cancel) if cancel is not None else call)
    except RunCancelled:
        raise
    except Exception as exc:  # no python3, a timeout, bad output: the intake goes on without the code
        log.info("intake.scan_failed", error_type=type(exc).__name__)
        return None
    if not isinstance(data, dict) or not data.get("ok"):
        log.info(
            "intake.scan_failed",
            error=str((data or {}).get("error", ""))[:200] if isinstance(data, dict) else "",
        )
        return None
    return RepoScan.from_reply(terms, data)


async def existing_paths(sandbox: SandboxHandle, paths: list[str]) -> tuple[set[str], set[str]] | None:
    """(files, folders): which paths are files and which are folders in the worktree; None when the check cannot
    run."""
    if not paths:
        return set(), set()
    try:
        data = await _sandbox_json(
            sandbox,
            ["python3", "-c", scan_script()],
            {"op": "exists", "root": sandbox.root, "paths": paths},
            30,
        )
    except Exception as exc:
        log.info("intake.exists_failed", error_type=type(exc).__name__)
        return None
    if not isinstance(data, dict) or not data.get("ok"):
        return None
    return {str(p) for p in data.get("files") or []}, {str(p) for p in data.get("dirs") or []}


async def symbol_map(sandbox: SandboxHandle, paths: list[str]) -> str:
    """Classes and functions of the given files (the sandbox's ctags repo map); "" when it cannot run."""
    if not paths:
        return ""
    try:
        data = await _sandbox_json(
            sandbox,
            ["python3", REPOMAP],
            {"root": sandbox.root, "paths": paths, "priority": paths, "max_tokens": MAP_TOKENS},
            60,
        )
    except Exception as exc:
        log.info("intake.map_failed", error_type=type(exc).__name__)
        return ""
    text = str(data.get("map") or "") if isinstance(data, dict) else ""
    return "" if text == "(no symbols found)" else text


# ---------------------------------------------------------------------- stage 3: analysis
def _triage_json(triage: IntakeTriage) -> str:
    return json.dumps(triage.model_dump(exclude={"search_terms"}), sort_keys=True)


def _candidate_line(c: Candidate) -> str:
    parts = [f"- {c.path} ({c.lines} lines)"]
    if c.hits:
        parts.append("matches " + ", ".join(f"{t} x{n}" for t, n in c.hits.items()))
    if c.name_terms:
        parts.append("path matches " + ", ".join(c.name_terms))
    if c.importer_count:
        shown = ", ".join(c.importers[:5])
        more = f" and {c.importer_count - 5} more" if c.importer_count > 5 else ""
        parts.append(f"imported by {c.importer_count} file(s): {shown}{more}")
    if c.named:
        parts.append("named in the request")
    return "; ".join(parts)


def analysis_message(
    *,
    text: str,
    history: str,
    triage: IntakeTriage,
    scan: RepoScan,
    symbols: str,
    risks: dict[str, str],
    languages: str,
) -> str:
    """The analyst's user message. The first look is a fenced JSON block (the demo model reads it back)."""
    out = [f"## Request\n{text.strip()}"]
    if history:
        out.append(history)
    out.append(
        "## First look (a small model that saw only the message)\n```json\n" + _triage_json(triage) + "\n```"
    )
    folders = ", ".join(f"{d} ({n})" for d, n in scan.top_dirs.items())
    repo = [
        "## Repository",
        f"Languages: {languages}. Text files: {scan.files_total}, source files: {scan.source_files}.",
        f"Top folders (files): {folders}." if folders else "",
    ]
    if scan.named_files:
        repo.append("Paths the request names or the user mentioned: " + ", ".join(scan.named_files))
    if scan.missing_paths:
        repo.append("Paths the request names that do not exist yet: " + ", ".join(scan.missing_paths))
    out.append("\n".join(r for r in repo if r))
    head = "## Code search for: " + (", ".join(scan.terms) or "(no search words)")
    if scan.candidates:
        lines = [_candidate_line(c) for c in scan.candidates[:SHOWN_CANDIDATES]]
        out.append(
            head
            + "\nBest match first. Importers are found by module name, so they are approximate.\n"
            + "\n".join(lines)
        )
    else:
        out.append(head + "\nNo file matched these words.")
    if risks:
        out.append(
            "## Risk words in the request (hints, not facts)\n"
            + "\n".join(f'- {tag}: "{word}"' for tag, word in risks.items())
        )
    if symbols:
        out.append("## Classes and functions in these files\n" + symbols)
    if scan.excerpts:
        blocks = [f"### {e.path} ({e.lines} lines)\n{e.text}" for e in scan.excerpts]
        out.append(
            "## Code (whole short files; else the head and the lines that match)\n\n" + "\n\n".join(blocks)
        )
    return "\n\n".join(out)


async def analyse(
    turn: SessionTurn, sandbox: SandboxHandle, triage: IntakeTriage, scan: RepoScan, risks: dict[str, str]
) -> IntakeAnalysis | None:
    """Stage 3. None when no model gives a usable answer in time (the turn goes on with the triage)."""
    from app.agent.prompts import system_prompt

    symbols = await symbol_map(sandbox, [c.path for c in scan.candidates[:MAP_FILES]])
    message = analysis_message(
        text=turn.text,
        history=turn.history,
        triage=triage,
        scan=scan,
        symbols=symbols,
        risks=risks,
        languages=", ".join(turn.settings.get("languages") or []) or "unknown",
    )
    messages = [
        {"role": "system", "content": system_prompt(ANALYSIS_ROLE, extra=schema_block(IntakeAnalysis))},
        {"role": "user", "content": message},
    ]
    try:
        _, parsed = await asyncio.wait_for(
            turn.utility_call(
                ANALYSIS_ROLE,
                ANALYSIS_KIND,
                messages,
                max_tokens=ANALYSIS_MAX_TOKENS,
                schema=IntakeAnalysis,
                cacheable=True,
            ),
            ANALYSIS_TOTAL_S,
        )
    except RunCancelled:
        raise
    except Exception as exc:  # no model, a timeout, a budget, bad output twice: keep the triage
        log.info("intake.analysis_skipped", error_type=type(exc).__name__)
        return None
    return parsed if isinstance(parsed, IntakeAnalysis) else None


# ---------------------------------------------------------------------- rules
def _type_and_plan_rules(result: IntakeResult, *, files_known: bool, notes: list[str]) -> tuple[str, bool]:
    kind, plan, est = result.type, result.needs_plan, result.est_files
    if kind == "question":
        return kind, plan
    if kind == "quick_edit" and est >= 4:
        kind = "feature"
        notes.append(f"type feature, not quick_edit: {est} files is not a quick edit")
    paths = [f.path for f in result.affected_files]
    if files_known and kind == "docs" and any(not is_doc(p) and _ext(p) in CODE_EXT for p in paths):
        kind = "quick_edit" if est <= 3 else "feature"
        notes.append(f"type {kind}, not docs: the change edits code files")
    if kind == "new_project" and not plan:
        plan = True
        notes.append("needs_plan: a new project is always planned")
    elif kind == "refactor" and est > 5 and not plan:
        plan = True
        notes.append(f"needs_plan: a refactor of {est} files is planned")
    elif files_known and kind in {"feature", "refactor"} and est > 8 and not plan:
        plan = True
        notes.append(f"needs_plan: {est} files is too large for one task")
    elif files_known and plan and kind in SMALL_TYPES and est <= 2 and not result.cross_module:
        plan = False
        notes.append(f"no plan: a {kind} of {est} file(s) in one module is one task")
    return kind, plan


def finalize(
    triage: IntakeTriage,
    analysis: IntakeAnalysis | None,
    *,
    text: str,
    scan: RepoScan | None = None,
    existing: set[str] | None = None,
    folders: set[str] | None = None,
    root: str = "",
    allow_secrets: bool = False,
    skipped: str = "",
) -> IntakeResult:
    """The intake's final answer, checked by code. Pure: the turn and the tests call it the same way.

    `existing`: which of the analysis's paths are files in the worktree (None: unknown, the paths are kept).
    `folders`: which of them are folders (a folder is not a file to change, even as "add")."""
    notes: list[str] = []
    words = request_risks(text)
    if analysis is None:
        tags: list[str] = list(triage.risk_tags)
        evidence = [f'{tag}: the request says "{word}"' for tag, word in words.items()]
        for tag, word in words.items():
            if tag not in tags:
                tags.append(tag)
                notes.append(f'risk {tag} added: the request says "{word}" and no model read the code')
        est = triage.est_files if triage.type == "question" else min(max(triage.est_files, 1), 500)
        result = IntakeResult(
            type=triage.type,
            needs_plan=triage.needs_plan,
            risk_tags=cast("list[RiskTag]", sorted(set(tags))),
            est_files=est,
            hard=triage.hard,
            summary=triage.summary,
            depth="scan" if scan is not None else "message",
            evidence=evidence,
            skipped=skipped,
            clarity=triage.clarity,
            questions=triage.questions if triage.clarity == "unclear" else [],
        )
        kind, plan = _type_and_plan_rules(result, files_known=False, notes=notes)
        return result.model_copy(update={"type": kind, "needs_plan": plan, "adjustments": notes})

    kind = analysis.type
    if kind == "question":  # the turn is already a build turn: the analyst found nothing to change
        kind = triage.type
        notes.append(f"type {kind}: the analysis said question, but the message asks for a change")
    files: list[AffectedFile] = []
    dropped: list[str] = []
    for f in analysis.affected_files:
        p = normalize_path(f.path, root)
        if p is None or (not allow_secrets and is_secret(p)):
            dropped.append(f.path)
            continue
        change = f.change
        if folders and p in folders:
            dropped.append(p)
            continue
        if existing is not None:
            if change == "add" and p in existing:
                change = "modify"
            elif change != "add" and p not in existing:
                dropped.append(p)
                continue
        if all(g.path != p for g in files):
            files.append(AffectedFile(path=p, change=change, why=f.why))
    files = files[:MAX_AFFECTED]
    if dropped:
        notes.append(
            f"dropped {len(dropped)} path(s) that are not files of the project: {', '.join(dropped[:5])}"
        )
    if existing is None and analysis.affected_files:
        notes.append("the paths could not be checked against the project")
    if files:
        # A doc noted next to a code change (README) is listed but not counted: est_files decides the cheap path
        # (cheap_max_files, ADR 0028), and a README line does not make a change larger.
        counted = files if kind == "docs" else [f for f in files if not is_doc(f.path)]
        est = len(counted) or len(files)
        if est < len(files):
            notes.append(f"est_files {est}: {len(files) - est} doc file(s) listed but not counted")
    else:
        est = max(triage.est_files, 1)
        notes.append(f"est_files {est}: the analysis named no file of the project, so the first guess stays")
    cross = analysis.scope in {"cross_module", "project_wide"}
    modules = code_modules(f.path for f in files)
    if not cross and len(modules) >= MODULE_SPREAD:
        cross = True
        notes.append(
            f"cross_module: the changed code spans {len(modules)} modules ({', '.join(sorted(modules)[:4])})"
        )
    tags = [str(r.tag) for r in analysis.risks]
    evidence = [f"{r.tag}: {r.evidence or 'named by the analysis'}" for r in analysis.risks]
    for tag, why in path_risks(f.path for f in files).items():
        if tag not in tags:
            tags.append(tag)
            notes.append(f"risk {tag} added: {why}")
            evidence.append(f"{tag}: {why}")
    result = IntakeResult(
        type=kind,
        needs_plan=analysis.needs_plan,
        risk_tags=cast("list[RiskTag]", sorted(set(tags))),
        est_files=est,
        hard=analysis.hard,
        summary=analysis.summary.strip() or triage.summary,
        cross_module=cross,
        affected_files=files,
        depth="code",
        confidence=analysis.confidence,
        evidence=evidence,
        # ADR 0053: the model that read the code decides; its questions can name what it found.
        clarity=analysis.clarity,
        questions=(analysis.questions or triage.questions) if analysis.clarity == "unclear" else [],
    )
    kind, plan = _type_and_plan_rules(result, files_known=True, notes=notes)
    return result.model_copy(update={"type": kind, "needs_plan": plan, "adjustments": notes})


# ---------------------------------------------------------------------- the pipeline
async def repository_intake(
    turn: SessionTurn, sandbox: SandboxHandle, triage: IntakeTriage, *, guessed: bool, setting: str
) -> IntakeResult:
    """Stages 2 and 3 after the triage, then the rules. The caller handles questions and plan mode."""
    risks = request_risks(turn.text)
    terms, named = search_inputs(triage, turn.text, turn.mentions)
    scan = None
    if setting != "off":
        scan = await scan_repo(sandbox, terms, named, turn.cancel)
    run, why = analysis_needed(triage, scan, setting=setting, risks=risks, guessed=guessed)
    analysis = await analyse(turn, sandbox, triage, scan, risks) if run and scan is not None else None
    if run and analysis is None:
        why = "the code analysis gave no usable answer"
    found = None
    if analysis is not None:
        paths = [p for p in (normalize_path(f.path, sandbox.root) for f in analysis.affected_files) if p]
        found = await existing_paths(sandbox, paths)
    result = finalize(
        triage,
        analysis,
        text=turn.text,
        scan=scan,
        existing=found[0] if found else None,
        folders=found[1] if found else None,
        root=sandbox.root,
        allow_secrets=sandbox.allow_secrets,
        skipped=why,
    )
    log.info(
        "intake.result",
        session_id=turn.session_id,
        depth=result.depth,
        type=result.type,
        needs_plan=result.needs_plan,
        est_files=result.est_files,
        risk_tags=result.risk_tags,
        hard=result.hard,
        cross_module=result.cross_module,
        files=[f.path for f in result.affected_files][:10],
        candidates=len(scan.candidates) if scan else None,
        adjustments=result.adjustments,
        skipped=result.skipped,
        clarity=result.clarity,
        questions=len(result.questions),
    )
    return result
