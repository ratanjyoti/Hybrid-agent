"""Rule engine over routing.yaml (plan section 5.3): the first matching rule wins."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.core.settings import Settings, get_settings
from app.registry.overrides import RoutingOverrides, apply_to_routing
from app.registry.schema import Budget, RoutingDefaults, RoutingFile, Rule, When, cached_routing_file


@dataclass
class TaskFeatures:
    type: str = "feature"
    risk_tags: list[str] = field(default_factory=list)
    hard: bool = False
    est_files: int = 1
    cross_module: bool = False
    needs_plan: bool = False
    stage: str = "execute"  # plan | execute | review
    mode: str = "build"  # ask | plan | build
    policy: str = "auto"
    context_tokens_estimate: int = 0
    languages: list[str] = field(default_factory=list)
    attempts: int = 0


@dataclass(frozen=True)
class RouteDecision:
    rule_id: str
    role: str
    review: str | None
    budget: Budget
    reason: str
    mode: str = "execute"  # or advise_then_open (ADR 0013): advisor call, open executor, frontier review


def effective_policy(policy: str, profile: str) -> str:
    """The policy the rules see. An `auto` session under a frontier_only or open_only profile (an evaluation project's,
    or the default set on the Models page) routes like that policy: frontier_only keeps the frontier executor and its
    budget (ADR 0013, F2)."""
    return profile if policy == "auto" and profile in {"frontier_only", "open_only"} else policy


def small_task(f: TaskFeatures, defaults: RoutingDefaults) -> bool:
    """ADR 0028: a task the cheap executor may take when the open models fail: a few files, not hard, not
    cross-module, not risky and not a new project."""
    return (
        f.est_files <= defaults.cheap_max_files
        and not (f.hard or f.cross_module or f.risk_tags)
        and f.type != "new_project"
    )


def cheap_step(f: TaskFeatures, defaults: RoutingDefaults) -> bool:
    """ADR 0028: whether this task gets the cheap executor before the frontier executor. Only under the hybrid
    policy: open_only never pays, and frontier_only does not use the open executor."""
    return defaults.cheap_executor and f.policy == "auto" and small_task(f, defaults)


def _matches(w: When, f: TaskFeatures) -> bool:
    checks: list[bool] = []
    if w.type_in is not None:
        checks.append(f.type in w.type_in)
    if w.needs_plan is not None:
        checks.append(f.needs_plan == w.needs_plan)
    if w.stage is not None:
        checks.append(f.stage == w.stage)
    if w.risk_any is not None:
        checks.append(bool(set(w.risk_any) & set(f.risk_tags)))
    if w.hard is not None:
        checks.append(f.hard == w.hard)
    if w.est_files_gt is not None:
        checks.append(f.est_files > w.est_files_gt)
    if w.cross_module is not None:
        checks.append(f.cross_module == w.cross_module)
    if w.mode is not None:
        checks.append(f.mode == w.mode)
    if w.policy is not None:
        checks.append(f.policy == w.policy)
    if w.context_tokens_gt is not None:
        checks.append(f.context_tokens_estimate > w.context_tokens_gt)
    if w.attempts_gte is not None:
        checks.append(f.attempts >= w.attempts_gte)
    if w.any is not None:
        checks.append(any(_matches(sub, f) for sub in w.any))
    return all(checks)


def _reason(rule: Rule, f: TaskFeatures) -> str:
    w = rule.when
    parts = []
    if w.type_in is not None:
        parts.append(f"type={f.type}")
    if w.risk_any is not None:
        parts.append("risk=" + ",".join(sorted(set(w.risk_any) & set(f.risk_tags))))
    if w.hard:
        parts.append("hard")
    if w.mode is not None:
        parts.append(f"mode={f.mode}")
    if w.any is not None:
        hits = []
        if f.hard:
            hits.append("hard")
        if f.cross_module:
            hits.append("cross-module")
        if f.est_files > 8:
            hits.append(f"{f.est_files} files")
        parts.append(" or ".join(hits))
    return f"{rule.id}: " + (", ".join(p for p in parts if p) or "default")


class Router:
    def __init__(self, routing: RoutingFile) -> None:
        self.routing = routing

    def with_overrides(self, overrides: RoutingOverrides | None) -> Router:
        if overrides is None or overrides.defaults is None:
            return self
        return Router(apply_to_routing(self.routing, overrides))

    @property
    def defaults(self) -> RoutingDefaults:
        return self.routing.defaults

    def budget_for(self, role: str, tier: str | None = None) -> Budget:
        d = self.routing.defaults
        if role in {"planner", "planner_deep"} and d.planner_budget is not None:
            return d.planner_budget
        if tier == "frontier" or role in {
            "planner",
            "planner_deep",
            "advisor",
            "reviewer",
            "frontier_executor",
            "devops_executor",
            "rescue",
        }:
            return d.frontier_budget
        if tier == "small" or role in {"small", "intake", "judge", "reviewer_lite"}:
            return d.small_budget
        return d.open_budget

    def route(self, f: TaskFeatures) -> RouteDecision:
        for rule in self.routing.rules:
            if _matches(rule.when, f):
                role = rule.then.role
                # Session policy overrides (plan 5.3 profiles are applied by the registry; these map roles).
                if f.policy == "frontier_only" and role == "open_executor":
                    role = "frontier_executor"
                mode = rule.then.mode
                if role != "frontier_executor" or f.policy == "frontier_only":
                    mode = "execute"
                if mode == "advise_then_open":
                    # The open executor does the work, so it gets the open budget and a required frontier review.
                    return RouteDecision(
                        rule.id,
                        "open_executor",
                        "required",
                        rule.then.budget or self.budget_for("open_executor"),
                        _reason(rule, f) + " (advisor plans, open model works)",
                        mode,
                    )
                # A rule's own budget is for the role it names: a role the policy changed gets that role's budget
                # (frontier_only turns R9's open executor into the frontier executor, not onto the open budget).
                budget = (rule.then.budget if role == rule.then.role else None) or self.budget_for(role)
                return RouteDecision(rule.id, role, rule.then.review, budget, _reason(rule, f), mode)
        raise RuntimeError("routing.yaml has no catch-all rule")  # prevented by schema validation


def get_router(settings: Settings | None = None) -> Router:
    s = settings or get_settings()
    path = Path(s.ROUTING_CONFIG)
    return Router(cached_routing_file(str(path), path.stat().st_mtime))
