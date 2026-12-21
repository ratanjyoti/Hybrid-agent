"""Project names, verification overrides and readable validation errors (QA fixes, ADR 0043)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent.session_turn import verify_config
from app.api.deps import current_user
from app.api.projects import ProjectPatch, VerifyCommands, patch_project, router
from app.core.errors import install_error_handlers, validation_message
from app.db.models import Project
from app.db.session import get_db
from app.sandbox.detect import RepoSnapshot, detect

PYLIB = '[project]\nname = "x"\n[project.optional-dependencies]\ndev = ["pytest", "ruff"]\n'


@pytest.fixture
def client() -> TestClient:
    """The projects router with the app's error handlers; validation fails before any database work."""

    async def no_db() -> AsyncIterator[None]:
        yield None

    app = FastAPI()
    install_error_handlers(app)
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_db] = no_db
    app.dependency_overrides[current_user] = lambda: SimpleNamespace(id="u1")
    return TestClient(app)


def _error(r: Any) -> dict[str, Any]:
    assert r.status_code == 422, r.text
    err: dict[str, Any] = r.json()["error"]
    assert err["code"] == "validation_error"
    assert err["details"]["errors"]
    return err


def test_validation_message_names_the_field() -> None:
    long = [{"loc": ["body", "name"], "msg": "String should have at most 200 characters"}]
    assert validation_message(long) == "Name: String should have at most 200 characters"
    url = [{"loc": ["body", "source", "git", "url"], "msg": "Value error, Use an https git URL"}]
    assert validation_message(url) == "URL: Use an https git URL"
    rate = [
        {"loc": ["body", "defaults", "review_sample_rate"], "msg": "Input should be less than or equal to 1"}
    ]
    assert validation_message(rate) == "Review sample rate: Input should be less than or equal to 1"
    item = [{"loc": ["body", "verify", "build", 3], "msg": "Input should be a valid string"}]
    assert validation_message(item) == "Build: Input should be a valid string"
    assert validation_message([{"loc": ["body"], "msg": "field required"}]) == "Field required"
    text = [{"loc": ["body", "text"], "msg": "String should have at most 20000 characters"}]
    assert validation_message(text) == "Message: String should have at most 20000 characters"
    assert validation_message([]) == "The request is not valid"


def test_create_rejects_a_blank_or_control_character_name(client: TestClient) -> None:
    blank = {"name": "   ", "source": {"type": "empty", "template": "blank"}}
    err = _error(client.post("/api/v1/projects", json=blank))
    assert err["message"] == "Name: String should have at least 1 character"

    nul = {"name": "QA nul\u0000x", "source": {"type": "empty", "template": "blank"}}
    assert _error(client.post("/api/v1/projects", json=nul))["message"] == (
        "Name: Must not contain control characters"
    )

    long = {"name": "x" * 201, "source": {"type": "empty", "template": "blank"}}
    assert _error(client.post("/api/v1/projects", json=long))["message"] == (
        "Name: String should have at most 200 characters"
    )

    git = {"name": "repo", "source": {"type": "git", "url": "github.com/octocat/Hello-World"}}
    assert _error(client.post("/api/v1/projects", json=git))["message"].startswith(
        "URL: Use an https git URL without credentials"
    )


def test_patch_rejects_a_blank_name_and_a_bad_branch(client: TestClient) -> None:
    pid = "01M9TT3YTHKX5F9TSZQNYMT3WR"
    assert _error(client.patch(f"/api/v1/projects/{pid}", json={"name": " \t "}))["message"].startswith(
        "Name: "
    )
    assert _error(client.patch(f"/api/v1/projects/{pid}", json={"name": "a\u0000"}))["message"] == (
        "Name: Must not contain control characters"
    )
    err = _error(client.patch(f"/api/v1/projects/{pid}", json={"default_branch": "bad branch name!"}))
    assert err["message"] == "Default branch: Use only letters, digits and . _ / -"
    err = _error(client.patch(f"/api/v1/projects/{pid}", json={"default_branch": "main\n"}))
    assert err["message"].startswith("Default branch: ")
    err = _error(client.patch(f"/api/v1/projects/{pid}", json={"verify": {"build": ["make"] * 21}}))
    assert err["message"].startswith("Build: List should have at most 20 items")


def test_upload_rejects_a_blank_name(client: TestClient) -> None:
    files = {"file": ("x.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")}
    err = _error(client.post("/api/v1/projects/upload", data={"name": "   "}, files=files))
    assert err["message"].startswith("Name: ")


def test_names_are_stored_trimmed() -> None:
    assert ProjectPatch(name="  my project  ").name == "my project"


class _FakeDB:
    def __init__(self, project: Project) -> None:
        self.project = project

    async def get(self, _model: object, pid: str) -> Project | None:
        return self.project if pid == self.project.id else None

    async def commit(self) -> None:
        return None

    async def refresh(self, _obj: object) -> None:
        return None


def _project(settings: dict[str, Any]) -> Project:
    return Project(
        id="p1",
        owner_id="u1",
        name="QA pylib",
        source_type="empty",
        repo_url=None,
        default_branch="main",
        volume_name="ca_ws_p1",
        status="ready",
        error=None,
        settings=settings,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


async def _save(project: Project, body: dict[str, Any]) -> dict[str, Any]:
    db, user = cast(Any, _FakeDB(project)), cast(Any, SimpleNamespace(id="u1"))
    await patch_project(project.id, ProjectPatch.model_validate(body), db, user)
    return dict(project.settings or {})


async def test_rename_only_save_keeps_the_detected_commands() -> None:
    """projects-import-1: the settings page saves every box; empty boxes must not switch the checks off."""
    detected = detect(RepoSnapshot({"pyproject.toml"}, has_tests_dir=True, pyproject=PYLIB)).to_dict()
    project = _project({"verify_detected": detected})
    before = verify_config(project.settings).to_dict()

    # What the settings page sends now (only filled stages), and what it sent before the fix (every stage []).
    for verify in ({"test_narrow": None}, {s: [] for s in ("setup", "build", "lint", "typecheck", "test")}):
        settings = await _save(project, {"name": "QA pylib renamed", "network": "bridge", "verify": verify})
        assert "verify" not in settings
        assert verify_config(settings).to_dict() == before
    assert project.name == "QA pylib renamed"
    assert before["source"] == "detected" and before["lint"] == ["ruff check --no-fix ."]


async def test_a_filled_stage_is_stored_alone_and_wins() -> None:
    detected = detect(RepoSnapshot({"pyproject.toml"}, has_tests_dir=True, pyproject=PYLIB)).to_dict()
    project = _project({"verify_detected": detected, "verify": {s: [] for s in ("setup", "lint", "test")}})
    settings = await _save(project, {"verify": {"test": ["  pytest -x  ", " "], "lint": []}})
    assert settings["verify"] == {"test": ["pytest -x"]}
    cfg = verify_config(settings)
    assert cfg.source == "settings"
    assert cfg.test == ["pytest -x"]
    assert cfg.lint == ["ruff check --no-fix ."]


def test_commands_with_nul_are_rejected() -> None:
    with pytest.raises(ValueError, match="NUL"):
        VerifyCommands.model_validate({"setup": ["pip install\u0000"]})
