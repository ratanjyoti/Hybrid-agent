# ADR 0001: Record architecture decisions

- Status: accepted
- Date: 2026-12-08

## Context
The project is built from `project_development_plan.md`, which is the single source of truth. Builders (people or AI
agents) need to know when and why the build departs from it.

## Decision
Every deviation from the plan's design gets a short ADR in `docs/adr/NNNN-title.md` with: context, decision,
alternatives, consequences. Small details (naming inside a module, a helper function) need none.

## Alternatives
- Edit the plan in place: loses the record of what changed and why.
- Record deviations only in `docs/progress.md`: mixes the build log with design decisions.

## Consequences
A reader can rebuild the reasoning from the plan plus the ADR folder. `docs/progress.md` links to new ADRs.
