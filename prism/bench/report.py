"""Aggregate ``results.jsonl`` into per-(task, condition) tables with paired deltas vs. C0."""

from __future__ import annotations

import json
import random
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from prism.bench.conditions import PLANNER

BASELINE = "C0_baseline"
PLANNER_PREFIX = tuple(sorted({c.split("_", 1)[0] for c in PLANNER}))  # C7, C8, C9, C10, C11, ...


def load(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if p.is_dir():
        p = p / "results.jsonl"
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:  # blank or torn line (runner killed mid-write)
            continue
    from prism.bench.metrics import MAX_GAP_S

    _backfill_subagents(rows, p.with_name("prism.sqlite"))
    _attach_decisions(rows, p.with_name("prism.sqlite"))
    # Aborted runs (usage limit) are re-run; stalled runs (cache expired mid-run) are invalid.
    return [r for r in rows if not r.get("aborted")
            and (r["metrics"].get("max_request_gap_s") or 0) <= MAX_GAP_S]


def _backfill_subagents(rows: list[dict[str, Any]], db: Path) -> None:
    """Results written before the ``subagents`` metric existed: count from the run store."""
    missing = [r for r in rows if "subagents" not in r.get("metrics", {})]
    if not missing or not db.is_file():
        return
    from prism.bench.metrics import subagent_calls
    from prism.core.store import Store

    store = Store(db)
    for r in missing:
        r["metrics"]["subagents"] = subagent_calls(store.events(r["run_id"], "tool_call"))


def _attach_decisions(rows: list[dict[str, Any]], db: Path) -> None:
    """The Planner's choices per run (``plan`` events), so a cell's effect can be read next to
    the decisions behind it: a Planner cell with none is a baseline in disguise (F27)."""
    if not db.is_file():
        return
    from prism.core.store import Store

    by_run: dict[str, Counter] = defaultdict(Counter)
    for run_id, data in Store(db)._conn().execute(
            "SELECT run_id, data FROM events WHERE kind='plan'").fetchall():
        d = json.loads(data)
        if d.get("idle"):  # the idle control: what it would have applied, never applied
            by_run[run_id][f"would {d.get('would') or 'leave'}"] += 1
        else:
            by_run[run_id][d.get("chosen") or "leave"] += 1
    for r in rows:
        r["decisions"] = dict(by_run.get(r.get("run_id", ""), {}))


def bootstrap_ci(xs: list[float], n: int = 2000, alpha: float = 0.05, seed: int = 0) -> tuple[float, float] | None:
    if len(xs) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(n))
    return means[int(alpha / 2 * n)], means[int((1 - alpha / 2) * n) - 1]


def _no_subagent_cost(rs: list[dict[str, Any]]) -> float | None:
    xs = [r["metrics"]["cost_usd"] for r in rs if not r["metrics"].get("subagents")]
    return statistics.fmean(xs) if xs else None


def summarize(records: list[dict[str, Any]], baseline: str = BASELINE) -> list[dict[str, Any]]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in records:
        groups[(r["task"], r["harness"], r["condition"])].append(r)
    base_cost = {(r["task"], r["harness"], r["rep"]): r["metrics"]["cost_usd"]
                 for r in records if r["condition"] == baseline}
    rows = []
    for (task, harness, cond), rs in sorted(groups.items()):
        m = [r["metrics"] for r in rs]
        paired = [(r["metrics"]["cost_usd"], base_cost[(task, harness, r["rep"])])
                  for r in rs if (task, harness, r["rep"]) in base_cost]
        deltas = [c - b for c, b in paired]
        base_mean = statistics.fmean(b for _, b in paired) if paired else 0.0
        # Paired ratio of means: mean(cost - C0) / mean(C0), with a bootstrap CI over the
        # per-rep deltas. (A mean of per-rep ratios is dominated by the cheapest baseline reps.)
        ci = bootstrap_ci(deltas)
        # The same comparison among runs where the agent spawned no subagent (unpaired: the
        # agent's choice differs between reps), so that choice does not masquerade as an effect.
        own = _no_subagent_cost(rs)
        base = _no_subagent_cost(groups.get((task, harness, baseline), []))
        decisions: Counter = Counter()
        for r in rs:
            decisions.update(r.get("decisions") or {})
        rows.append({
            "task": task, "harness": harness, "condition": cond, "baseline": baseline, "n": len(rs),
            "decisions": dict(decisions.most_common()),
            "decision_runs": sum(1 for r in rs if r.get("decisions")),
            "subagent_runs": sum(1 for x in m if x.get("subagents")),
            "delta_no_subagent_pct": (own / base - 1) * 100 if own is not None and base else None,
            "success_rate": statistics.fmean(1.0 if r["success"] else 0.0 for r in rs),
            "cost_usd": statistics.fmean(x["cost_usd"] for x in m),
            "delta_cost_pct": statistics.fmean(deltas) / base_mean * 100 if base_mean else None,
            "delta_cost_ci": ci,
            "delta_cost_ci_pct": (ci[0] / base_mean * 100, ci[1] / base_mean * 100)
            if ci and base_mean else None,
            "transforms": statistics.fmean(sum(x["transforms"].values()) for x in m),
            "saved_vs_native": statistics.fmean(x.get("transform_saved_vs_native", 0) for x in m),
            "cache_hit_rate": statistics.fmean(x["cache_hit_rate"] or 0 for x in m),
            "api_calls": statistics.fmean(x["api_calls"] for x in m),
            "peak_context": statistics.fmean(x["peak_context_tokens"] for x in m),
            "local_saved": statistics.fmean(x["local_tokens_saved"] for x in m),
            "debt_tokens": statistics.fmean(x["recovery_debt_tokens"] for x in m),
            "expands": statistics.fmean(x["expands"] for x in m),
            "wall_s": statistics.fmean(r["wall_s"] for r in rs),
            "harness_reported_cost": statistics.fmean(r["harness_reported_cost_usd"] or 0 for r in rs),
        })
    return rows


def decisions_cell(r: dict[str, Any]) -> str:
    """``m3_delegate 6, leave 4 (5/5 runs)``; a Planner cell without decisions says so."""
    if r.get("decisions"):
        return (", ".join(f"{k} {v}" for k, v in r["decisions"].items())
                + f" ({r.get('decision_runs', 0)}/{r['n']} runs)")
    return "**none**" if r["condition"].startswith(PLANNER_PREFIX) else "—"


def markdown(rows: list[dict[str, Any]], title: str = "PrismBench results") -> str:
    baseline = rows[0]["baseline"] if rows else BASELINE
    head = (f"| task | harness | condition | n | success | cost $ | Δcost vs {baseline} [95% CI] | "
            "Planner decisions | subagent runs | Δ w/o subagents | cache hit | calls | peak ctx | "
            "transforms | local saved | saved vs native | debt tok | expands | wall s |")
    out = [f"## {title}", "",
           ("Δ is the paired ratio of means; **bold** when the CI excludes 0. \"Planner decisions\" "
            "are the choices behind a Planner cell's effect (**none**: the cell is a baseline in "
            "disguise). \"Δ w/o subagents\" compares only runs where the agent spawned no subagent "
            "(unpaired, no CI)."),
           "", head, "|" + "---|" * 19]
    for r in rows:
        d = sub = "—"
        if r.get("delta_no_subagent_pct") is not None and r["condition"] != baseline:
            sub = f"{r['delta_no_subagent_pct']:+.1f}%"
        if r["delta_cost_pct"] is not None and r["condition"] != baseline:
            ci = r.get("delta_cost_ci_pct")
            d = f"{r['delta_cost_pct']:+.1f}%" + (f" [{ci[0]:+.0f}, {ci[1]:+.0f}]" if ci else "")
            if ci and (ci[0] > 0 or ci[1] < 0):
                d = f"**{d}**"
        out.append(
            f"| {r['task']} | {r['harness']} | {r['condition']} | {r['n']} | "
            f"{r['success_rate']:.0%} | {r['cost_usd']:.4f} | {d} | {decisions_cell(r)} | "
            f"{r.get('subagent_runs', 0)}/{r['n']} | {sub} | {r['cache_hit_rate']:.0%} | "
            f"{r['api_calls']:.1f} | {r['peak_context']:,.0f} | {r.get('transforms', 0):.1f} | "
            f"{r['local_saved']:,.0f} | {r.get('saved_vs_native', 0):,.0f} | "
            f"{r['debt_tokens']:,.0f} | {r['expands']:.1f} | {r['wall_s']:.1f} |")
    return "\n".join(out) + "\n"
