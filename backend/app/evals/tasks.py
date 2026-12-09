"""Evaluation task files (plan section 15, Appendix D): `evals/tasks/*.yaml`."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class EvalTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    repo: str
    setup: list[str] = Field(default_factory=list)
    prompt: str = Field(min_length=1)
    hidden_tests: str
    solution: str | None = None  # reference solution: checks the task and drives the demo-mode scripts
    test_command: str
    timeout_s: int = Field(default=1200, ge=30, le=7200)
    difficulty: Literal["easy", "medium", "hard"]
    tags: list[str] = Field(default_factory=list)


def evals_root() -> Path:
    """The folder that contains `evals/` (task paths are relative to it). `/` in the containers, the repo locally."""
    env = os.environ.get("EVALS_ROOT")
    if env:
        return Path(env)
    for candidate in (Path("/"), Path(__file__).resolve().parents[3]):
        if (candidate / "evals" / "tasks").is_dir():
            return candidate
    return Path("/")


def resolve(path: str, root: Path | None = None) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (root or evals_root()) / p


def load_tasks(
    dataset: str = "evals/tasks", limit: int | None = None, root: Path | None = None
) -> list[EvalTask]:
    """Task files in name order; `limit` keeps the first N."""
    folder = resolve(dataset, root)
    if not folder.is_dir():
        raise FileNotFoundError(f"No task folder at {folder}")
    tasks = []
    for f in sorted(folder.glob("*.yaml")):
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        tasks.append(EvalTask.model_validate(data))
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("Two task files use the same id")
    return tasks[:limit] if limit else tasks


def read_tree(folder: Path) -> dict[str, bytes]:
    """Every file under folder, keyed by its relative POSIX path (skips caches and installed packages)."""
    skip = {"node_modules", "__pycache__", ".pytest_cache", ".git", ".venv", "dist", ".mypy_cache"}
    out: dict[str, bytes] = {}
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if any(part in skip or part.endswith(".egg-info") for part in rel.parts):
            continue
        if p.is_file():
            out[rel.as_posix()] = p.read_bytes()
    return out
