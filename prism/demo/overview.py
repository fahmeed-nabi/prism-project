"""The demo's second view: the whole benchmark at a glance, and the same modules on every harness.

Computed from the results, not typed in: per task, the cost change of the Planner, the naive stack
and the best single module vs. the unmodified harness (paired, with a bootstrap CI, as in the
reports); and per harness, which modules load and which native features overlap them.

The Planner's cells can come from a later batch than the matrix (``results`` takes several bench
out dirs): each Planner version is paired with its own same-time baseline (``conditions.
baseline_of``), the stack and the single modules with the matrix's.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from prism.adapters.base import PROFILES, capability_matrix
from prism.bench.conditions import baseline_of
from prism.bench.report import load, summarize

# the order the talk walks through them
TASKS = ["suite_fix", "diff_review", "doc_qa", "bug_fix", "log_triage", "sla_credit", "lock_leak",
         "api_changes"]
# tasks a Planner version's priors were calibrated on; later versions saw every task
IN_SAMPLE = {"C7_planner": {"suite_fix", "diff_review", "doc_qa", "bug_fix", "log_triage"}}
PLANNERS = {"C7_planner": "Prism Planner v1", "C9_planner_v3": "Prism Planner v3",
            "C11_planner_v5": "Prism Planner v5"}
SINGLE = {"C1_pdout": "M1b summarize", "C3_delegate": "M3 delegate", "C4_offload": "M4 offload"}
MODULES = {"m1a_tool_router": "M1a tool router", "m1b_pd_out": "M1b summarize, expand on demand",
           "m2_masking": "M2 mask old outputs", "m3_delegate": "M3 delegate to a cheaper model",
           "m4_offload": "M4 offload to a file", "m5_result_cache": "M5 reuse results"}
HARNESS_LABELS = {"claude_code": "Claude Code", "pi": "Pi", "proxy_only": "Any harness (proxy only)"}


def _cell(row: dict[str, Any] | None, label: str) -> dict[str, Any] | None:
    if row is None or row.get("delta_cost_pct") is None:
        return None
    ci = row.get("delta_cost_ci_pct")
    return {"label": label, "pct": round(row["delta_cost_pct"], 1),
            "ci": [round(ci[0], 1), round(ci[1], 1)] if ci else None,
            "significant": bool(ci and (ci[0] > 0 or ci[1] < 0)),
            "success": row["success_rate"], "n": row["n"]}


def _dirs(results: str | Path | list[str | Path] | None) -> list[Path]:
    paths = [results] if isinstance(results, (str, Path)) else list(results or [])
    return [Path(p) for p in paths if (Path(p) / "results.jsonl").is_file()]


def benchmark(results: str | Path | list[str | Path], planner: str = "C7_planner") -> dict[str, Any]:
    by_dir = {d: load(d) for d in _dirs(results)}
    matrix: dict[tuple, dict] = {}
    plan: dict[tuple, dict] = {}
    for recs in by_dir.values():
        if any(r["condition"] == "C0_baseline" for r in recs):
            matrix.update({(r["task"], r["condition"]): r for r in summarize(recs)})
        if any(r["condition"] == planner for r in recs):
            # the matrix's baseline where the batch has one (the chart's reference, as for the
            # stack and the single modules), else the batch's own same-time baseline
            conds = {r["condition"] for r in recs}
            base = "C0_baseline" if "C0_baseline" in conds else baseline_of(planner, conds)
            rows = summarize(recs, baseline=base)
            plan.update({r["task"]: r for r in rows if r["condition"] == planner})
    seen = IN_SAMPLE.get(planner)
    tasks = []
    for task in TASKS:
        singles = [c for c in (_cell(matrix.get((task, k)), v) for k, v in SINGLE.items()) if c]
        best = min(singles, key=lambda c: c["pct"]) if singles else None
        tasks.append({"task": task, "in_sample": seen is None or task in seen,
                      "planner": _cell(plan.get(task), PLANNERS.get(planner, planner)),
                      "stack": _cell(matrix.get((task, "C6_stack")), "all modules stacked"),
                      "best": best})
    return {"runs": sum(len(r) for r in by_dir.values()), "tasks": tasks,
            "planner": planner, "planner_label": PLANNERS.get(planner, planner),
            "grouped": seen is not None}


def harnesses() -> dict[str, Any]:
    matrix = capability_matrix(list(MODULES))
    return {
        "harnesses": [{"name": n, "label": HARNESS_LABELS.get(n, n)} for n in PROFILES],
        "modules": [{"name": m, "label": label,
                     "support": {h: not matrix[h][m] for h in PROFILES}} for m, label in MODULES.items()],
        "native": [{"harness": HARNESS_LABELS.get(p.name, p.name), "feature": f.name,
                    "module": MODULES.get(f.overlaps, f.overlaps)}
                   for p in PROFILES.values() for f in p.native],
    }


def overview(results: str | Path | list[str | Path] | None, planner: str = "C7_planner") -> dict[str, Any]:
    out: dict[str, Any] = {"harness": harnesses()}
    if _dirs(results):
        out["benchmark"] = benchmark(results, planner)
    return out
