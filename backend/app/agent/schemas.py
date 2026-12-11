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


class Requirement(_Model):
    id: str  # R1, R2, ...
    text: str = Field(min_length=1)


class Contract(_Model):
    """What must be true after the task (ADR 0016), written from the request alone: never from the code."""

    requirements: list[Requirement] = Field(default_factory=list, max_length=12)
    assumptions: list[str] = Field(default_factory=list, max_length=8)  # what the request left open
    testable: bool = True  # false: no behaviour a test can check (docs, config, styling)


class LogicTest(_Model):
    requirement: str = ""  # the requirement id it checks
    idea: str = ""  # the case it tries, in one line
    path: str = ""  # where it belongs, e.g. tests/test_transfer.py; the backend picks the file name
    code: str = Field(min_length=1)  # a complete test file


class LogicHunt(_Model):
    """Tests that try to break the change (ADR 0016)."""

    tests: list[LogicTest] = Field(default_factory=list, max_length=5)
    open_questions: list[str] = Field(default_factory=list, max_length=4)


class LogicJudgement(_Model):
    test: int = Field(ge=1)  # 1-based number of the failed test
    verdict: Literal["violation", "test_wrong", "unclear"]
    reason: str = ""


class LogicReview(_Model):
    """The checker's second look at its failed tests: a real violation, a wrong test, or an unclear requirement."""

    judgements: list[LogicJudgement] = Field(default_factory=list)


class JudgeVerdict(_Model):
    """The escalation judge's advice after a failed check (ADR 0012). The rules check it before it is used."""

    action: Literal["continue", "fix_environment", "escalate", "stop"]
    reason: str = ""
    confidence: float = Field(default=0.5, ge=0, le=1)


class AdvisorAdvice(_Model):
    """The advisor's fix plan (ADR 0013): one tool-free frontier call; the open executor carries it out."""

    diagnosis: str = Field(min_length=1)  # what is wrong, or what the task needs, in a few sentences
    steps: list[str] = Field(min_length=1, max_length=12)  # concrete edits in order: file, function, change
    code_hints: str = ""  # short code fragments for the hard parts (not whole files)
    risks: list[str] = Field(default_factory=list, max_length=6)  # what to watch out for

    def render(self) -> str:
        lines = ["Diagnosis: " + self.diagnosis.strip(), "Steps:"]
        lines += [f"{i}. {s.strip()}" for i, s in enumerate(self.steps, start=1)]
        if self.code_hints.strip():
            lines.append("Code hints:\n" + self.code_hints.strip())
        if self.risks:
            lines.append("Watch out for:\n" + "\n".join(f"- {r.strip()}" for r in self.risks))
        return "\n".join(lines)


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
    attempt_history: list[str] = Field(default_factory=list)  # one line per failed check (ADR 0012)
    trigger: str = ""
    from_model: str = ""


def schema_block(model: type[BaseModel]) -> str:
    """The JSON schema of `model`, for a system prompt (stable text: keys sorted)."""
    import json

    return f"{model.__name__} JSON schema:\n" + json.dumps(model.model_json_schema(), sort_keys=True)
