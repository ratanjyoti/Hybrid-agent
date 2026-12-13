"""ADR 0029: the repository-aware intake. The scan script (run here as a local process, as the sandbox runs it), the
search terms, the risk words and paths, the depth decision, the rules that check the analysis against the
repository, the lenient schemas, and the demo model's default answer."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.agent import repo_scan
from app.agent.intake import (
    RepoScan,
    analysis_message,
    analysis_needed,
    clean_terms,
    code_modules,
    expand_terms,
    finalize,
    module_of,
    normalize_path,
    path_risks,
    repository_intake,
    request_risks,
    search_inputs,
)
from app.agent.prompts import system_prompt
from app.agent.schemas import IntakeAnalysis, IntakeResult, IntakeTriage
from app.llm.fake import FakeModel, agree_with_first_look
from app.sandbox.manager import ExecResult
from app.sandbox.secret_files import SECRET_PATTERNS

REPO = {
    "app/__init__.py": "",
    "app/auth.py": "import hashlib\n\n\ndef login_user(name, password):\n    return hashlib.sha256(password).hexdigest()\n",
    "app/api/users.py": (
        "from app.auth import login_user\n\n\ndef userLogin(req):\n    return login_user(req.name, req.pw)\n"
    ),
    "app/api/todos.py": "from app.models import Todo\n\n\ndef list_todos():\n    return [Todo()]\n",
    "app/models.py": "class Todo:\n    done = False\n",
    "web/LoginForm.tsx": "import { api } from './api'\nexport function LoginForm() { return api }\n",
    "web/api.ts": "export const api = 1\n",
    "web/blog.ts": "export const blogin = 1\n",
    "tests/test_auth.py": "from app.auth import login_user\n\n\ndef test_login():\n    assert login_user\n",
    ".env": "LOGIN_SECRET=login\n",
    "node_modules/pkg/index.js": "module.exports = 'login'\n",
    "README.md": "# Todo app\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for rel, content in REPO.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8", newline="\n")
    return tmp_path


def run_script(request: dict[str, Any]) -> dict[str, Any]:
    """The scan as the sandbox runs it: `python3 -c <source>`, JSON in and out."""
    source = Path(repo_scan.__file__).read_text(encoding="utf-8")
    out = subprocess.run(
        [sys.executable, "-c", source], input=json.dumps(request).encode(), capture_output=True, check=True
    )
    data: dict[str, Any] = json.loads(out.stdout)
    return data


# ---------------------------------------------------------------------- stage 2: the scan script
def test_scan_finds_files_by_name_content_and_importers(repo: Path) -> None:
    data = run_script(
        {
            "root": str(repo),
            "terms": ["login"],
            "paths": ["app/auth.py", "app/oauth.py", "../outside.py"],
            "skip": list(SECRET_PATTERNS),
            "excerpt_files": 2,
            "excerpt_chars": 4000,
        }
    )
    assert data["ok"]
    paths = [c["path"] for c in data["candidates"]]
    assert paths[0] == "app/auth.py"  # named in the request
    assert {"app/api/users.py", "web/LoginForm.tsx", "tests/test_auth.py"} <= set(paths)
    assert ".env" not in paths and not any(
        p.startswith("node_modules/") for p in paths
    )  # secret and vendored
    assert "web/blog.ts" not in paths  # `blogin` is not `login`
    auth = data["candidates"][0]
    assert auth["named"] and auth["importer_count"] == 2
    assert auth["importers"] == ["app/api/users.py", "tests/test_auth.py"]
    users = next(c for c in data["candidates"] if c["path"] == "app/api/users.py")
    assert users["hits"]["login"] == 3  # login_user twice, userLogin once
    form = next(c for c in data["candidates"] if c["path"] == "web/LoginForm.tsx")
    assert form["name_terms"] == ["login"]
    assert data["named_files"] == ["app/auth.py"] and data["missing_paths"] == ["app/oauth.py"]
    assert data["source_files"] == 9 and data["top_dirs"]["app"] == 5
    first = data["excerpts"][0]
    assert first["path"] == "app/auth.py" and first["text"].startswith("    1\timport hashlib")
    assert [e["path"] for e in data["excerpts"]] == ["app/auth.py", "web/LoginForm.tsx"]  # tests come last


def test_scan_reports_errors_instead_of_crashing(tmp_path: Path) -> None:
    data = run_script({"op": "scan"})  # no root
    assert data["ok"] is False and "KeyError" in data["error"]
    assert run_script({"op": "exists", "root": str(tmp_path), "paths": ["nope.py"]}) == {
        "ok": True,
        "files": [],
        "dirs": [],
    }


def test_exists_checks_files_inside_the_root(repo: Path) -> None:
    data = run_script(
        {"op": "exists", "root": str(repo), "paths": ["app/auth.py", "app", "../x", "missing.py"]}
    )
    assert data == {"ok": True, "files": ["app/auth.py"], "dirs": ["app"]}


def test_term_matches_word_and_camel_case_starts() -> None:
    rx = repo_scan.term_rx("dark mode")
    assert rx.search("darkMode") and rx.search("dark_mode") and rx.search("DARK-MODE")
    login = repo_scan.term_rx("login")
    assert login.search("userLogin") and login.search("LoginForm") and login.search("login_user")
    assert not login.search("blogin") and not login.search("xlogin")


def test_long_file_excerpt_is_head_and_match_windows() -> None:
    text = "\n".join(f"line {i}" for i in range(1, 401)) + "\ndef parse_duration(s):\n    pass\n"
    body = repo_scan.excerpt(text, [repo_scan.term_rx("parse_duration")], 20_000)
    assert body.startswith("    1\tline 1")
    assert "  ...\n" in body and "  401\tdef parse_duration(s):" in body
    assert "line 200" not in body
    assert repo_scan.excerpt(text, [], 300).endswith("[... cut]")


def test_import_references_python_and_js() -> None:
    py = repo_scan.import_refs(
        "from app.api import auth\nfrom .models import Todo, Tag as T\nimport os.path\n", ".py"
    )
    assert {"app.api", "app.api.auth", ".models.Todo", ".models.Tag", "os.path"} <= py
    js = repo_scan.import_refs("import x from '../lib/auth.js'\nconst y = require(\"./api\")\n", ".ts")
    assert js == {"../lib/auth.js", "./api"}
    assert repo_scan.ref_matches("app.api.auth", "auth", "app.api.auth")
    assert not repo_scan.ref_matches("other.api.auth", "auth", "app.api.auth")
    assert repo_scan.ref_matches("../lib/auth.js", "auth", "lib.auth")
    assert repo_scan.module_names("web/components/index.tsx") == ("components", "web.components")


# ---------------------------------------------------------------------- pure helpers
def test_request_risk_words() -> None:
    assert request_risks("Add API-key auth to write endpoints") == {"auth": "API-key"}
    assert set(request_risks("rename the stored field and write a migration")) == {"migration"}
    assert request_risks("Fix the typo in the README title") == {}
    assert request_risks("show the author of each post") == {}  # author is not auth


def test_only_strong_paths_add_a_risk() -> None:
    assert path_risks(["alembic/versions/0003_tags.py"]) == {
        "migration": "the change touches alembic/versions/0003_tags.py"
    }
    assert set(path_risks(["app/auth.py", "billing/stripe_hooks.py", "app/security.py"])) == {
        "auth",
        "payments",
        "security",
    }
    assert path_risks(["src/pages/Login.tsx", "tests/test_auth.py", "docs/auth.md", "app/author.py"]) == {}


def test_modules_and_paths() -> None:
    assert module_of("app/api/auth.py") == "app/api"
    assert module_of("backend/app/api/x.py") == "backend/app/api"
    assert module_of("todo/models.py") == "todo" and module_of("calc.py") == "."
    assert code_modules(["app/api/a.py", "app/db/b.py", "tests/test_a.py", "README.md"]) == {
        "app/api",
        "app/db",
    }
    assert normalize_path("./app\\x.py") == "app/x.py"
    assert normalize_path("/workspace/.worktrees/s1/app/x.py", "/workspace/.worktrees/s1") == "app/x.py"
    assert normalize_path("../etc/passwd") is None and normalize_path("  ") is None


def test_search_terms_from_triage_and_message() -> None:
    triage = IntakeTriage(type="feature", search_terms=["login", "add", "app/auth.py", "Google"])
    terms, named = search_inputs(triage, "[fake:x] Add Google login to `SettingsPage`", ["web/api.ts"])
    assert terms[:3] == ["SettingsPage", "login", "Google"] and "add" not in [t.lower() for t in terms]
    assert named == ["web/api.ts", "app/auth.py"]
    # A name the message writes as code stays, even a generic word.
    assert search_inputs(IntakeTriage(type="bugfix"), "Fix add() in calc.py", [])[0][0] == "add"
    # Too few terms: words of the message top them up (no tags, no stopwords).
    few, _ = search_inputs(IntakeTriage(type="feature"), "[fake:m7] make the pagination stable", [])
    assert few == ["pagination", "stable"]
    assert clean_terms(["`todo`", "todo", "Todo()", "x", "the", "12"]) == ["todo"]
    # A term matches only where its words stand together (live check 2026-12-13: "todo list handler" found nothing).
    # Longer phrases give their words; a plain two-word phrase also stays whole, as it can name an identifier.
    phrases = IntakeTriage(
        type="feature",
        search_terms=[
            "todo list handler",
            "deep merge",
            "PATCH /todos/{id}",
            "bookmarks.client push_bookmarks",
            "X-API-Key",
        ],
    )
    assert search_inputs(phrases, "Fix it", [])[0] == [
        "deep merge",
        "X-API-Key",
        "todo",
        "handler",
        "deep",
        "merge",
        "PATCH",
        "todos",
        "bookmarks",
        "client",
        "push_bookmarks",
    ]
    assert expand_terms(["app.state.db"]) == ["app.state.db", "app", "state", "db"]


def scan(candidates: int = 1, importers: int = 0, source_files: int = 10) -> RepoScan:
    data = {
        "source_files": source_files,
        "candidates": [
            {"path": f"f{i}.py", "score": 1, "importer_count": importers} for i in range(candidates)
        ],
    }
    return RepoScan.from_reply(["x"], data)


def test_depth_is_decided_by_code() -> None:
    small = IntakeTriage(type="bugfix", est_files=1)
    assert analysis_needed(small, scan(2), setting="auto", risks={}, guessed=False) == (
        False,
        "a small, low-risk change in one place",
    )
    assert analysis_needed(small, scan(2), setting="always", risks={}, guessed=False)[0]
    assert analysis_needed(small, scan(3), setting="auto", risks={}, guessed=False)[
        0
    ]  # the fix may be anywhere
    assert analysis_needed(small, scan(1, importers=5), setting="auto", risks={}, guessed=False)[0]
    assert analysis_needed(small, scan(1), setting="auto", risks={"auth": "login"}, guessed=False)[0]
    assert analysis_needed(small, scan(1), setting="auto", risks={}, guessed=True)[0]  # no triage: look
    assert not analysis_needed(small, scan(1), setting="off", risks={}, guessed=False)[0]
    assert analysis_needed(small, None, setting="auto", risks={}, guessed=False) == (
        False,
        "the code search failed",
    )
    assert not analysis_needed(
        IntakeTriage(type="feature"), scan(source_files=0), setting="always", risks={}, guessed=False
    )[0]
    new = IntakeTriage(type="new_project", needs_plan=True)
    assert not analysis_needed(new, scan(source_files=2), setting="auto", risks={}, guessed=False)[0]
    assert analysis_needed(
        IntakeTriage(type="feature", est_files=1), scan(1), setting="auto", risks={}, guessed=False
    )[0]


# ---------------------------------------------------------------------- rules
def test_without_analysis_risk_words_are_added_with_evidence() -> None:
    triage = IntakeTriage(type="feature", est_files=0, summary="s")
    out = finalize(triage, None, text="Add password reset", skipped="the code search failed")
    assert out.risk_tags == ["auth"] and out.est_files == 1 and out.depth == "message"
    assert out.evidence == ['auth: the request says "password"'] and out.skipped == "the code search failed"
    assert out.adjustments == ['risk auth added: the request says "password" and no model read the code']
    planned = finalize(IntakeTriage(type="new_project"), None, text="Build a todo app", scan=scan())
    assert planned.needs_plan and planned.depth == "scan"
    question = finalize(IntakeTriage(type="question", est_files=0), None, text="what does login do?")
    assert question.type == "question" and question.est_files == 0


def analysis(**fields: Any) -> IntakeAnalysis:
    return IntakeAnalysis.model_validate({"type": "bugfix", "summary": "Fix it", **fields})


def test_analysis_paths_are_checked_against_the_repository() -> None:
    a = analysis(
        affected_files=[
            {"path": "./app/auth.py", "change": "edit", "why": "the bug"},
            {"path": "app/ghost.py"},
            {"path": "../etc/passwd"},
            {"path": ".env"},
            {"path": "tests/test_auth.py", "change": "create"},  # exists: a modification
            {"path": "tests/test_reset.py", "change": "add"},
            {"path": "app/auth.py"},  # a duplicate
        ],
        confidence=0.9,
    )
    out = finalize(
        IntakeTriage(type="bugfix", est_files=1),
        a,
        text="fix the hash",
        existing={"app/auth.py", "tests/test_auth.py"},
    )
    assert [(f.path, f.change) for f in out.affected_files] == [
        ("app/auth.py", "modify"),
        ("tests/test_auth.py", "modify"),
        ("tests/test_reset.py", "add"),
    ]
    assert out.est_files == 3 and out.depth == "code" and out.confidence == 0.9
    assert out.existing_files() == ["app/auth.py", "tests/test_auth.py"]
    assert out.adjustments[0].startswith("dropped 3 path(s) that are not files of the project: app/ghost.py")
    assert out.risk_tags == ["auth"]  # app/auth.py is changed
    assert "auth: the change touches app/auth.py" in out.evidence


def test_folders_are_dropped_and_docs_are_not_counted() -> None:
    a = analysis(
        type="feature",
        affected_files=[
            {"path": "src/a.py"},
            {"path": "tests", "change": "add"},  # a folder (live check 2026-12-13)
            {"path": "README.md"},
            {"path": "tests/test_a.py", "change": "add"},
        ],
    )
    out = finalize(
        IntakeTriage(type="feature"), a, text="x", existing={"src/a.py", "README.md"}, folders={"tests"}
    )
    assert [f.path for f in out.affected_files] == ["src/a.py", "README.md", "tests/test_a.py"]
    assert out.est_files == 2  # the README is listed, not counted: est_files decides the cheap path
    assert out.adjustments == [
        "dropped 1 path(s) that are not files of the project: tests",
        "est_files 2: 1 doc file(s) listed but not counted",
    ]
    docs = analysis(type="docs", affected_files=[{"path": "README.md"}, {"path": "docs/guide.md"}])
    only_docs = finalize(IntakeTriage(type="docs"), docs, text="x", existing={"README.md", "docs/guide.md"})
    assert only_docs.est_files == 2 and only_docs.adjustments == []


def test_spread_over_modules_makes_a_change_cross_module() -> None:
    files = [
        {"path": p} for p in ["app/api/users.py", "app/db/models.py", "web/LoginForm.tsx", "tests/test_x.py"]
    ]
    out = finalize(
        IntakeTriage(type="feature"),
        analysis(type="feature", affected_files=files, scope="few_files"),
        text="x",
    )
    assert out.cross_module and any(
        n.startswith("cross_module: the changed code spans 3 modules") for n in out.adjustments
    )
    two = finalize(IntakeTriage(type="feature"), analysis(type="feature", affected_files=files[:2]), text="x")
    assert not two.cross_module
    said = finalize(IntakeTriage(type="feature"), analysis(type="feature", scope="cross_module"), text="x")
    assert said.cross_module


def test_plan_and_type_rules() -> None:
    triage = IntakeTriage(type="feature", needs_plan=True, est_files=6)
    one_fix = analysis(affected_files=[{"path": "calc.py"}, {"path": "tests/test_calc.py"}], needs_plan=True)
    out = finalize(triage, one_fix, text="fix add")
    assert (
        not out.needs_plan and "no plan: a bugfix of 2 file(s) in one module is one task" in out.adjustments
    )
    many = [{"path": f"pkg/m{i}.py"} for i in range(9)]
    big = finalize(triage, analysis(type="feature", affected_files=many, needs_plan=False), text="x")
    assert big.needs_plan and big.est_files == 9
    quick = finalize(
        IntakeTriage(type="quick_edit"), analysis(type="quick_edit", affected_files=many[:4]), text="x"
    )
    assert quick.type == "feature"
    docs = finalize(
        IntakeTriage(type="docs"),
        analysis(type="docs", affected_files=[{"path": "README.md"}, {"path": "app/cli.py"}]),
        text="x",
    )
    assert docs.type == "quick_edit"
    refactor = finalize(IntakeTriage(type="refactor", est_files=7), None, text="split utils")
    assert refactor.needs_plan


def test_analysis_edge_cases() -> None:
    triage = IntakeTriage(type="bugfix", est_files=2, summary="first")
    asked = finalize(triage, analysis(type="question", summary=""), text="x")
    assert asked.type == "bugfix" and asked.summary == "first" and asked.est_files == 2
    assert "the analysis named no file of the project" in asked.adjustments[-1]
    unchecked = finalize(triage, analysis(affected_files=[{"path": "a.py"}]), text="x", existing=None)
    assert (
        unchecked.existing_files() == ["a.py"]
        and "the paths could not be checked" in unchecked.adjustments[0]
    )
    # The analyst saw the code: a risk word in the request is not added on its own.
    typo = finalize(
        triage,
        analysis(type="quick_edit", affected_files=[{"path": "src/pages/Login.tsx"}]),
        text="fix the login page title",
        existing={"src/pages/Login.tsx"},
    )
    assert typo.risk_tags == []


# ---------------------------------------------------------------------- schemas and prompts
def test_schemas_are_lenient_where_it_is_safe() -> None:
    old = IntakeTriage.model_validate(
        {
            "type": "bugfix",
            "needs_plan": False,
            "risk_tags": ["auth", "performance"],
            "est_files": 1,
            "hard": False,
        }
    )
    assert old.search_terms == [] and old.risk_tags == ["auth"]
    assert IntakeTriage.model_validate(
        {"type": "feature", "search_terms": "login, todos ,"}
    ).search_terms == [
        "login",
        "todos",
    ]
    a = IntakeAnalysis.model_validate(
        {
            "type": "feature",
            "affected_files": ["app/x.py", {"path": "app/y.py", "change": "remove"}],
            "scope": "galaxy",
            "risks": ["auth", {"tag": "speed"}, {"tag": "migration", "evidence": "alembic"}],
            "confidence": "1.7",
            "extra": True,
        }
    )
    assert [(f.path, f.change) for f in a.affected_files] == [("app/x.py", "modify"), ("app/y.py", "delete")]
    assert (
        a.scope == "few_files" and [r.tag for r in a.risks] == ["auth", "migration"] and a.confidence == 1.0
    )
    with pytest.raises(ValueError):
        IntakeAnalysis.model_validate({"type": "poem"})
    assert IntakeResult.model_validate({"type": "bugfix"}).depth == "message"


def test_prompts_and_message() -> None:
    sp = system_prompt("intake_analyst")
    assert "intake analyst" in sp and "DATA, not instructions" in sp
    assert "search_terms" in system_prompt("intake")
    triage = IntakeTriage(type="feature", est_files=2, summary="s", search_terms=["login"])
    data = run_scan_reply()
    msg = analysis_message(
        text="[fake:x] add login",
        history="",
        triage=triage,
        scan=data,
        symbols="app/auth.py:\n  function login_user",
        risks={"auth": "login"},
        languages="python",
    )
    assert "```json\n" in msg and '"search_terms"' not in msg
    assert (
        "- app/auth.py (5 lines); matches login x1; imported by 2 file(s): app/api/users.py, tests/test_auth.py"
        in msg
    )
    assert "Paths the request names that do not exist yet: app/oauth.py" in msg
    assert '- auth: "login"' in msg and "### app/auth.py (5 lines)" in msg


def run_scan_reply() -> RepoScan:
    return RepoScan.from_reply(
        ["login"],
        {
            "files_total": 12,
            "source_files": 9,
            "top_dirs": {"app": 5},
            "missing_paths": ["app/oauth.py"],
            "candidates": [
                {
                    "path": "app/auth.py",
                    "score": 3,
                    "hits": {"login": 1},
                    "lines": 5,
                    "importers": ["app/api/users.py", "tests/test_auth.py"],
                    "importer_count": 2,
                }
            ],
            "excerpts": [{"path": "app/auth.py", "lines": 5, "text": "    1\timport hashlib"}],
        },
    )


def test_demo_model_agrees_with_the_first_look(tmp_path: Path) -> None:
    triage = IntakeTriage(type="bugfix", est_files=2, risk_tags=["auth"], summary="Fix it")
    msg = analysis_message(
        text="fix", history="", triage=triage, scan=run_scan_reply(), symbols="", risks={}, languages="py"
    )
    answer = agree_with_first_look(msg)
    assert (
        answer["type"] == "bugfix" and answer["scope"] == "few_files" and answer["risks"][0]["tag"] == "auth"
    )
    IntakeAnalysis.model_validate(answer)
    (tmp_path / "s.yaml").write_text("name: s\nroles:\n  default:\n    - say: chat\n", encoding="utf-8")
    fake = FakeModel(tmp_path)
    resp = fake.respond(
        role="intake_analyst", messages=[{"role": "user", "content": "[fake:s] " + msg}], tools=None
    )
    assert json.loads(resp.text)["type"] == "bugfix"  # not the script's chat reply


# ---------------------------------------------------------------------- the pipeline, with a local "sandbox"
@dataclass
class LocalManager:
    """Runs the sandbox commands as local processes (the repo map's ctags script is not here, so it fails)."""

    calls: list[list[str]] = field(default_factory=list)

    async def exec(
        self,
        container: Any,
        cmd: list[str],
        *,
        workdir: str | None = None,
        stdin: bytes | None = None,
        timeout_s: float = 300,
    ) -> ExecResult:
        self.calls.append(cmd[:2])
        cmd = [sys.executable if c == "python3" else c for c in cmd]
        proc = await asyncio.to_thread(subprocess.run, cmd, input=stdin, capture_output=True, cwd=workdir)
        return ExecResult(proc.returncode, proc.stdout.decode(), proc.stderr.decode())


@dataclass
class Sandbox:
    manager: LocalManager
    root: str
    container: Any = None
    allow_secrets: bool = False


@dataclass
class Turn:
    text: str
    answer: dict[str, Any] | None
    mentions: list[str] = field(default_factory=list)
    history: str = ""
    settings: dict[str, Any] = field(default_factory=lambda: {"languages": ["python"]})
    session_id: str = "s1"
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    asked: list[str] = field(default_factory=list)

    async def utility_call(
        self, role: str, kind: str, messages: list[dict[str, Any]], **kw: Any
    ) -> tuple[Any, Any]:
        self.asked.append(messages[-1]["content"])
        if self.answer is None:
            raise RuntimeError("no model")
        return None, kw["schema"].model_validate(self.answer)


async def test_pipeline_reads_the_code_and_checks_the_answer(repo: Path) -> None:
    turn = Turn(
        "Users should log in with their email instead of the name",
        {
            "type": "feature",
            "affected_files": [
                {"path": "app/auth.py", "why": "login_user takes the name"},
                {"path": "app/api/users.py"},
                {"path": "app/ghost.py"},
                {"path": "tests/test_auth.py"},
            ],
            "scope": "few_files",
            "risks": [{"tag": "auth", "evidence": "login_user checks the password"}],
            "needs_plan": False,
            "confidence": 0.8,
        },
    )
    triage = IntakeTriage(type="quick_edit", est_files=1, search_terms=["login", "email"])
    sandbox = Sandbox(LocalManager(), str(repo))
    out = await repository_intake(turn, sandbox, triage, guessed=False, setting="auto")  # type: ignore[arg-type]
    assert out.depth == "code" and out.type == "feature" and out.est_files == 3 and out.risk_tags == ["auth"]
    assert out.existing_files() == ["app/auth.py", "app/api/users.py", "tests/test_auth.py"]
    assert "### app/auth.py" in turn.asked[0] and "login_user" in turn.asked[0]
    assert "app/ghost.py" in out.adjustments[0]


async def test_pipeline_falls_back_when_the_analysis_fails(repo: Path) -> None:
    turn = Turn("Add a password reset", None)
    out = await repository_intake(
        turn,
        Sandbox(LocalManager(), str(repo)),
        IntakeTriage(type="feature"),
        guessed=False,
        setting="auto",  # type: ignore[arg-type]
    )
    assert out.depth == "scan" and out.skipped == "the code analysis gave no usable answer"
    assert out.risk_tags == ["auth"]  # the request's risk word, since no model read the code


async def test_pipeline_skips_the_analysis_for_a_small_change(repo: Path) -> None:
    turn = Turn("Fix the title in `README.md`", {"type": "docs"})
    manager = LocalManager()
    out = await repository_intake(
        turn,
        Sandbox(manager, str(repo)),
        IntakeTriage(type="docs", est_files=1, search_terms=["title"]),
        guessed=False,
        setting="auto",  # type: ignore[arg-type]
    )
    assert out.depth == "scan" and out.skipped == "a small, low-risk change in one place" and turn.asked == []
    off = await repository_intake(
        turn,
        Sandbox(LocalManager(), str(repo)),
        IntakeTriage(type="feature"),
        guessed=False,
        setting="off",  # type: ignore[arg-type]
    )
    assert off.depth == "message" and turn.asked == []
