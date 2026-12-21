"""Markdown report of an evaluation run (saved under docs/eval_reports/)."""

from __future__ import annotations

from typing import Any


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.1f} %"


def _usd(v: float | None) -> str:
    return "-" if v is None else f"${v:.4f}"


def _secs(v: float | None) -> str:
    return "-" if v is None else f"{v:.0f} s"


def fmt_ratio(v: float | None) -> str:
    return "-" if v is None else f"{v:.3f}"


def _points(v: float) -> str:
    return f"{v * 100:+.1f}"


def _ci(ci: Any, fmt: Any) -> str:
    return "-" if not ci else f"{fmt(ci[0])} to {fmt(ci[1])}"


def render(run: dict[str, Any], results: list[dict[str, Any]]) -> str:
    """`run`: id, name, dataset, profiles, repeats, max_usd, estimate_usd, cost_usd, llm_mode, created_at, summary."""
    s = run.get("summary") or {}
    metrics: dict[str, dict[str, Any]] = s.get("metrics") or {}
    lines = [
        f"# Evaluation report: {run['name']}",
        "",
        f"- Run `{run['id']}`, {run['created_at']}, mode `{run.get('llm_mode', '?')}`",
        f"- Dataset `{run['dataset']}`, profiles {', '.join(run['profiles'])}, repeats {run['repeats']}",
        f"- Cost ${float(run['cost_usd']):.4f} (estimate ${float(run['estimate_usd']):.2f}, cap ${float(run['max_usd']):.2f})",
        "",
    ]
    if run.get("llm_mode") == "fake":
        lines += [
            "> Demo mode: scripted models apply each task's reference solution. This run tests the pipeline (sandbox,"
            " verifier, hidden tests, statistics); its resolve rates and costs are not a measurement of real models.",
            "",
        ]
    lines += [
        "## Metrics per profile",
        "",
        "| Profile | Tasks | Resolved | Resolve rate 95 % CI | Cost | Cost per task | Cost per resolved | p50 | p90"
        " | Escalation rate | Frontier token share | False-pass rate | Skipped |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for p, m in metrics.items():
        lines.append(
            f"| {p} | {m['tasks']} | {m['resolved']} ({_pct(m['resolve_rate'])})"
            f" | {_ci(m.get('resolve_rate_ci'), _pct)} | {_usd(m['cost_usd'])}"
            f" | {_usd(m['cost_per_task'])} | {_usd(m['cost_per_resolved'])} | {_secs(m['latency_p50_s'])}"
            f" | {_secs(m['latency_p90_s'])} | {_pct(m['escalation_rate'])} | {_pct(m['frontier_token_share'])}"
            f" | {_pct(m['false_pass_rate'])} | {m['skipped']} |"
        )
    for c in s.get("comparisons") or []:
        a, b = c["profile_a"], c["profile_b"]
        verdict = (
            "not enough data"
            if c["non_inferior"] is None
            else (
                f"{a} is non-inferior to {b} (lower CI bound above -{c['margin'] * 100:.0f} points)"
                if c["non_inferior"]
                else f"non-inferiority of {a} is not shown at a {c['margin'] * 100:.0f}-point margin"
            )
        )
        lines += [
            "",
            f"## Paired comparison: {a} vs {b}",
            "",
            f"- Pairs: {c['pairs']} (both resolved {c['both']}, only {a} {c['only_a']}, only {b} {c['only_b']},"
            f" neither {c['neither']})",
            f"- Resolve rate: {a} {_pct(c['resolve_rate_a'])}, {b} {_pct(c['resolve_rate_b'])};"
            f" difference {_points(c['diff'])} points, 95 % CI {_ci(c['diff_ci'], _points)}",
            f"- McNemar exact p = {c['p_value']:.4f}",
            f"- Cost ratio {a}/{b}: {fmt_ratio(c['cost_ratio'])}, 95 % CI {_ci(c['cost_ratio_ci'], fmt_ratio)}",
            f"- Reading: {verdict}",
        ]
    lines += [
        "",
        "## Per task",
        "",
        "| Task | " + " | ".join(run["profiles"]) + " |",
        "| --- |" + " --- |" * len(run["profiles"]),
    ]
    by_task: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for r in results:
        by_task.setdefault(r["task_ref"], {}).setdefault(r["profile"], []).append(r)
    for task in sorted(by_task):
        cells = []
        for p in run["profiles"]:
            rs = by_task[task].get(p, [])
            cells.append(
                ", ".join(
                    ("skipped" if r["status"] == "skipped" else ("pass" if r["resolved"] else "fail"))
                    + (f" {_usd(float(r['cost_usd']))}" if r["status"] != "skipped" else "")
                    + (" (false pass)" if r.get("false_pass") else "")
                    for r in rs
                )
                or "-"
            )
        lines.append(f"| {task} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "Statistics: paired by task; McNemar exact test on resolved / not resolved; 95 % bootstrap CIs with 2,000"
        " resamples and a fixed seed; a 95 % Wilson interval for each profile's resolve rate. About 90 paired tasks"
        " are needed to see a 10-point difference.",
        "",
    ]
    return "\n".join(lines)
