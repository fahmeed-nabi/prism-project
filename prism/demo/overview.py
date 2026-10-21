"""The demo's second view: the whole benchmark at a glance, and the same modules on every harness.

Computed from the results, not typed in: per task, the cost change of the Planner, the naive stack
and the best single module vs. the unmodified harness (paired, with a bootstrap CI, as in the
reports); and per harness, which modules load and which native features overlap them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from prism.adapters.base import PROFILES, capability_matrix
from prism.bench.report import load, summarize

# (task, calibrated on it?) in the order the talk walks through them
TASKS = [("suite_fix", True), ("diff_review", True), ("doc_qa", True), ("bug_fix", True),
         ("log_triage", True), ("sla_credit", False), ("lock_leak", False), ("api_changes", False)]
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


def benchmark(results: str | Path) -> dict[str, Any]:
    records = load(results)
    rows = {(r["task"], r["condition"]): r for r in summarize(records)}
    tasks = []
    for task, in_sample in TASKS:
        singles = [c for c in (_cell(rows.get((task, k)), v) for k, v in SINGLE.items()) if c]
        best = min(singles, key=lambda c: c["pct"]) if singles else None
        tasks.append({"task": task, "in_sample": in_sample,
                      "planner": _cell(rows.get((task, "C7_planner")), "Prism Planner"),
                      "stack": _cell(rows.get((task, "C6_stack")), "all modules stacked"),
                      "best": best})
    return {"runs": len(records), "tasks": tasks}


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


def overview(results: str | Path | None) -> dict[str, Any]:
    out: dict[str, Any] = {"harness": harnesses()}
    if results is not None and (Path(results) / "results.jsonl").is_file():
        out["benchmark"] = benchmark(results)
    return out
