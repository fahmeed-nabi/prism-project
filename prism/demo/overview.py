"""The demo's second and third views: the benchmark at a glance, the same modules on every
harness, and what happens on real repositories.

Computed from the results, not typed in: per task, the cost change of the Planner, the naive stack
and the best single module vs. the unmodified harness (paired, with a bootstrap CI, as in the
reports); per harness, which modules load and which native features overlap them; and per
workload (the synthetic tasks, then SWE-bench fixes, locate, review and masking), the pooled
paired change and how often a tool output is large enough for a module to act on.

The Planner's cells can come from a later batch than the matrix (``results`` takes several bench
out dirs): each Planner version is paired with its own same-time baseline (``conditions.
baseline_of``), the stack and the single modules with the matrix's.
"""

from __future__ import annotations

import json
import random
import sqlite3
from collections.abc import Callable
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


def _is_real(task: str) -> bool:
    return task.startswith("swe_")


def benchmark(results: str | Path | list[str | Path], planner: str = "C7_planner") -> dict[str, Any]:
    # real-repository batches have their own view
    by_dir = {d: recs for d in _dirs(results)
              if (recs := load(d)) and not all(_is_real(r["task"]) for r in recs)}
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


LARGE_OUTPUT = 5_000  # tokens: the smallest output any module's prior prices as worth acting on

# The workloads view 3 walks through, top to bottom: (key, label, condition, which tasks). A row
# pools every (task, rep) pair its condition has in a batch with that batch's same-time baseline;
# a condition of None is the Planner the demo shows.
WORKLOADS: list[tuple[str, str, str | None, Callable[[str], bool]]] = [
    ("synthetic", "{n} synthetic tasks built around one large output", None,
     lambda t: not _is_real(t)),
    ("fix", "Fix a real bug ({n} SWE-bench Verified issues)", None,
     lambda t: _is_real(t) and not t.startswith(("swe_locate_", "swe_review_"))),
    ("locate", "Find where the fix belongs ({n} real issues)", None,
     lambda t: t.startswith("swe_locate_")),
    ("review", "Find the fix in a real 3–27K-line commit ({n} issues)", None,
     lambda t: t.startswith("swe_review_")),
    ("mask", "Mask old outputs on the {n} longest-context fixes", "C2_masking", _is_real),
]


def pooled(pairs: list[tuple[float, float]], n: int = 4000, seed: int = 0) -> dict[str, Any] | None:
    """Paired ratio of means over (Prism, baseline) cost pairs, with a bootstrap CI over the
    pairs: the pooled comparison the results pages report."""
    if len(pairs) < 2:
        return None

    def ratio(ps: list[tuple[float, float]]) -> float:
        return (sum(a for a, _ in ps) / sum(b for _, b in ps) - 1) * 100

    rng = random.Random(seed)
    bs = sorted(ratio(rng.choices(pairs, k=len(pairs))) for _ in range(n))
    lo, hi = bs[int(0.025 * n)], bs[int(0.975 * n) - 1]
    return {"pct": round(ratio(pairs), 1), "ci": [round(lo, 1), round(hi, 1)],
            "significant": lo > 0 or hi < 0, "pairs": len(pairs)}


def _large_share(db: Path, run_ids: set[str]) -> tuple[int, int]:
    """(tool outputs of at least LARGE_OUTPUT tokens, all tool outputs) over these runs."""
    if not db.is_file() or not run_ids:
        return 0, 0
    large = total = 0
    con = sqlite3.connect(db)
    try:
        for run_id, data in con.execute("SELECT run_id, data FROM events WHERE kind='tool_result'"):
            if run_id in run_ids:
                total += 1
                large += (json.loads(data).get("tokens") or 0) >= LARGE_OUTPUT
    finally:
        con.close()
    return large, total


def real(results: str | Path | list[str | Path] | None, planner: str = "C7_planner") -> dict[str, Any]:
    """View 3: per workload, Prism's pooled paired cost change and the share of large outputs."""
    rows = []
    for key, label, cond, keep in WORKLOADS:
        cond = cond or planner
        pairs: list[tuple[float, float]] = []
        prism_ok = base_ok = large = total = 0
        tasks: set[str] = set()
        for d in _dirs(results):
            recs = [r for r in load(d) if keep(r["task"])]
            conds = {r["condition"] for r in recs}
            if cond not in conds:
                continue
            base = baseline_of(cond, conds)
            by = {(r["task"], r["harness"], r["rep"], r["condition"]): r for r in recs}
            run_ids: set[str] = set()
            for (task, harness, rep, c), r in by.items():
                b = by.get((task, harness, rep, base))
                if c != cond or b is None:
                    continue
                pairs.append((r["metrics"]["cost_usd"], b["metrics"]["cost_usd"]))
                prism_ok += bool(r["success"])
                base_ok += bool(b["success"])
                run_ids |= {r["run_id"], b["run_id"]}
                tasks.add(task)
            got = _large_share(d / "prism.sqlite", run_ids)
            large, total = large + got[0], total + got[1]
        cell = pooled(pairs)
        if cell is None:
            continue
        rows.append({"key": key, "label": label.format(n=len(tasks)), "condition": cond, **cell,
                     "success": [prism_ok, base_ok], "large_pct": round(100 * large / total, 1)
                     if total else None, "outputs": total})
    return {"rows": rows, "planner_label": PLANNERS.get(planner, planner), "large_tokens": LARGE_OUTPUT}


def overview(results: str | Path | list[str | Path] | None, planner: str = "C7_planner") -> dict[str, Any]:
    out: dict[str, Any] = {"harness": harnesses()}
    if _dirs(results):
        out["benchmark"] = benchmark(results, planner)
        out["real"] = real(results, planner)
    return out
