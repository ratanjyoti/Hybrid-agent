"""Structured model outputs and the handoff (plan Appendix B), as Pydantic models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TaskType = Literal[
    "question", "quick_edit", "bugfix", "feature", "new_project", "refactor", "devops", "review", "docs"
]
RiskTag = Literal[
    "auth", "crypto", "payments", "migration", "concurrency", "public_api", "security", "data_deletion"
]
RISK_TAGS: frozenset[str] = frozenset(RiskTag.__args__)  # type: ignore[attr-defined]
Scope = Literal["one_file", "few_files", "one_module", "cross_module", "project_wide"]
SCOPES: frozenset[str] = frozenset(Scope.__args__)  # type: ignore[attr-defined]
# ADR 0053: how clear the request is, and what to ask the user when it is not.
Clarity = Literal["clear", "assumed", "unclear"]
CLARITIES: frozenset[str] = frozenset(Clarity.__args__)  # type: ignore[attr-defined]
MAX_QUESTIONS = 3
QUESTION_CHARS = 300
CHANGE_WORDS = {
    "modify": "modify", "edit": "modify", "update": "modify", "change": "modify", "fix": "modify",
    "add": "add", "create": "add", "new": "add",
    "delete": "delete", "remove": "delete",
}  # fmt: skip


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _known_tags(value: Any) -> Any:
    """Drop risk tags the schema does not know ("performance"): a small model's extra tag is no reason to fail."""
    if isinstance(value, list):
        return [t for t in value if isinstance(t, str) and t in RISK_TAGS]
    return value


def _clarity(value: Any) -> str:
    """An unknown or missing clarity counts as clear: a model's odd answer must never stop the work to ask."""
    v = str(value or "").strip().lower()
    return v if v in CLARITIES else "clear"


def _questions(value: Any) -> list[str]:
    """At most MAX_QUESTIONS non-empty questions, each cut to QUESTION_CHARS. A single string is one question."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = [str(q).strip()[:QUESTION_CHARS] for q in value if isinstance(q, str | int) and str(q).strip()]
    return out[:MAX_QUESTIONS]


class _Clarity(_Model):
    """ADR 0053. `questions` only when `clarity` is unclear."""

    clarity: Clarity = "clear"
    questions: list[str] = Field(default_factory=list)

    @field_validator("clarity", mode="before")
    @classmethod
    def _clear(cls, v: Any) -> Any:
        return _clarity(v)

    @field_validator("questions", mode="before")
    @classmethod
    def _asked(cls, v: Any) -> Any:
        return _questions(v)


class _IntakeFields(_Clarity):
    type: TaskType
    needs_plan: bool = False
    risk_tags: list[RiskTag] = Field(default_factory=list)
    est_files: int = Field(default=1, ge=0)
    hard: bool = False
    summary: str = ""

    @field_validator("risk_tags", mode="before")
    @classmethod
    def _tags(cls, v: Any) -> Any:
        return _known_tags(v)


class IntakeTriage(_IntakeFields):
    """Stage 1 of the intake (ADR 0029): the small model's first look at the message, plus words to search the code
    for. It never sees the code."""

    search_terms: list[str] = Field(default_factory=list)

    @field_validator("search_terms", mode="before")
    @classmethod
    def _terms(cls, v: Any) -> Any:
        if isinstance(v, str):
            v = v.split(",")
        if isinstance(v, list):
            return [str(t).strip() for t in v if isinstance(t, str | int) and str(t).strip()][:12]
        return v


class AffectedFile(_Model):
    path: str
    change: Literal["modify", "add", "delete"] = "modify"
    why: str = ""

    @field_validator("change", mode="before")
    @classmethod
    def _change(cls, v: Any) -> Any:
        return CHANGE_WORDS.get(str(v).strip().lower(), "modify") if v is not None else "modify"

    @field_validator("why", mode="before")
    @classmethod
    def _why(cls, v: Any) -> Any:
        return str(v or "")[:300]


class RiskFinding(_Model):
    tag: RiskTag
    evidence: str = ""

    @field_validator("evidence", mode="before")
    @classmethod
    def _evidence(cls, v: Any) -> Any:
        return str(v or "")[:300]


class IntakeAnalysis(_Clarity):
    """Stage 3 of the intake (ADR 0029): a model that read the relevant code predicts the change."""

    type: TaskType
    summary: str = ""
    affected_files: list[AffectedFile] = Field(default_factory=list)
    scope: Scope = "few_files"
    hard: bool = False
    hard_reason: str = ""
    risks: list[RiskFinding] = Field(default_factory=list)
    needs_plan: bool = False
    confidence: float = Field(default=0.5, ge=0, le=1)

    @field_validator("affected_files", mode="before")
    @classmethod
    def _files(cls, v: Any) -> Any:
        if isinstance(v, list):  # a bare path is a file to modify
            return [{"path": f} if isinstance(f, str) else f for f in v][:60]
        return v

    @field_validator("risks", mode="before")
    @classmethod
    def _risks(cls, v: Any) -> Any:
        if isinstance(v, list):
            out = []
            for r in v:
                if isinstance(r, str):
                    r = {"tag": r}
                if isinstance(r, dict) and r.get("tag") in RISK_TAGS:
                    out.append(r)
            return out
        return v

    @field_validator("scope", mode="before")
    @classmethod
    def _scope(cls, v: Any) -> Any:
        return v if v in SCOPES else "few_files"

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence(cls, v: Any) -> Any:
        try:
            return min(1.0, max(0.0, float(v)))
        except (TypeError, ValueError):
            return 0.5


class IntakeResult(_IntakeFields):
    """What the turn acts on: the intake's final answer, checked by code against the repository (ADR 0029).

    `depth` says how far the intake looked: the message only, a code search too, or a model that read the code."""

    cross_module: bool = False
    affected_files: list[AffectedFile] = Field(default_factory=list)
    depth: Literal["message", "scan", "code"] = "message"
    confidence: float | None = None
    evidence: list[str] = Field(default_factory=list)  # why each risk tag is there
    adjustments: list[str] = Field(default_factory=list)  # what the rules changed, in plain words
    skipped: str = ""  # why the code analysis did not run

    def existing_files(self) -> list[str]:
        """The files the change modifies or deletes (they exist): a head start for the planner and the executor."""
        return [f.path for f in self.affected_files if f.change != "add"]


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
    dispute: str = ""  # ADR 0052: why a logic-check test the executor was given contradicts the request


class FileStat(_Model):
    path: str
    additions: int = 0
    deletions: int = 0


class LastVerification(_Model):
    stage: str
    failing_tests: list[str] = Field(default_factory=list)
    excerpt: str = ""
    feedback: str = ""  # ADR 0052: the logic check's feedback (its test, the checker's reason, how to object)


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
