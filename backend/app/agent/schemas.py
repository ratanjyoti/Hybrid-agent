"""Structured model outputs and the handoff (plan Appendix B), as Pydantic models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TaskType = Literal[
    "question", "quick_edit", "bugfix", "feature", "new_project", "refactor", "devops", "review", "docs"
]
RiskTag = Literal[
    "auth", "crypto", "payments", "migration", "concurrency", "public_api", "security", "data_deletion"
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class IntakeResult(_Model):
    type: TaskType
    needs_plan: bool = False
    risk_tags: list[RiskTag] = Field(default_factory=list)
    est_files: int = Field(default=1, ge=0)
    hard: bool = False
    summary: str = ""


class Acceptance(_Model):
    kind: Literal["command", "test"]
    value: str


class Adr(_Model):
    title: str
    decision: str
    alternatives: list[str] = Field(default_factory=list)
    why: str = ""


class PlanTask(_Model):
    id: str
    title: str
    description: str = ""
    type: Literal["feature", "bugfix", "refactor", "devops", "docs", "test"] = "feature"
    files_hint: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    acceptance: list[Acceptance] = Field(default_factory=list)
    risk_tags: list[RiskTag] = Field(default_factory=list)
    hard: bool = False
    est_files: int = Field(default=1, ge=0)


class PlanResult(_Model):
    title: str
    spec_md: str
    plan_md: str
    adrs: list[Adr] = Field(default_factory=list)
    tasks: list[PlanTask] = Field(min_length=1)


class ReviewIssue(_Model):
    severity: Literal["blocker", "major", "minor"]
    file: str = ""
    line: int | None = None
    message: str
    fix: str = ""


class ReviewResult(_Model):
    verdict: Literal["approve", "request_changes", "plan_conflict"]
    issues: list[ReviewIssue] = Field(default_factory=list)


class FinishArgs(_Model):
    status: Literal["done", "blocked"]
    summary: str = ""
    reason: Literal["plan_conflict", "missing_info", "other"] | None = None


class FileStat(_Model):
    path: str
    additions: int = 0
    deletions: int = 0


class LastVerification(_Model):
    stage: str
    failing_tests: list[str] = Field(default_factory=list)
    excerpt: str = ""


class Handoff(_Model):
    """Built by code from database state (plan 5.8); only `approaches_tried` comes from a model."""

    task: dict[str, Any]
    plan_excerpt: str = ""
    files_touched: list[FileStat] = Field(default_factory=list)
    diff: str = ""
    last_verification: LastVerification | None = None
    signatures_seen: list[str] = Field(default_factory=list)
    approaches_tried: list[str] = Field(default_factory=list)
    trigger: str = ""
    from_model: str = ""


def schema_block(model: type[BaseModel]) -> str:
    """The JSON schema of `model`, for a system prompt (stable text: keys sorted)."""
    import json

    return f"{model.__name__} JSON schema:\n" + json.dumps(model.model_json_schema(), sort_keys=True)
