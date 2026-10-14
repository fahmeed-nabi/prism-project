"""Aggregate ``results.jsonl`` into per-(task, condition) tables with paired deltas vs. C0."""

from __future__ import annotations

import json
import random
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

BASELINE = "C0_baseline"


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

    # Aborted runs (usage limit) are re-run; stalled runs (cache expired mid-run) are invalid.
    return [r for r in rows if not r.get("aborted")
            and (r["metrics"].get("max_request_gap_s") or 0) <= MAX_GAP_S]


def bootstrap_ci(xs: list[float], n: int = 2000, alpha: float = 0.05, seed: int = 0) -> tuple[float, float] | None:
    if len(xs) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(xs, k=len(xs))) for _ in range(n))
    return means[int(alpha / 2 * n)], means[int((1 - alpha / 2) * n) - 1]


def summarize(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in records:
        groups[(r["task"], r["harness"], r["condition"])].append(r)
    base_cost = {(r["task"], r["harness"], r["rep"]): r["metrics"]["cost_usd"]
                 for r in records if r["condition"] == BASELINE}
    rows = []
    for (task, harness, cond), rs in sorted(groups.items()):
        m = [r["metrics"] for r in rs]
        deltas = [r["metrics"]["cost_usd"] - base_cost[(task, harness, r["rep"])]
                  for r in rs if (task, harness, r["rep"]) in base_cost]
        rel = [d / base_cost[(task, harness, r["rep"])]
               for d, r in zip(deltas, rs) if base_cost.get((task, harness, r["rep"]))]
        rows.append({
            "task": task, "harness": harness, "condition": cond, "n": len(rs),
            "success_rate": statistics.fmean(1.0 if r["success"] else 0.0 for r in rs),
            "cost_usd": statistics.fmean(x["cost_usd"] for x in m),
            "delta_cost_pct": statistics.fmean(rel) * 100 if rel else None,
            "delta_cost_ci": bootstrap_ci(deltas),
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


def markdown(rows: list[dict[str, Any]], title: str = "PrismBench results") -> str:
    head = ("| task | harness | condition | n | success | cost $ | Δcost vs C0 | cache hit | calls | "
            "peak ctx | local saved | debt tok | expands | wall s |")
    out = [f"## {title}", "", head, "|" + "---|" * 14]
    for r in rows:
        d = "—" if r["delta_cost_pct"] is None else f"{r['delta_cost_pct']:+.1f}%"
        out.append(
            f"| {r['task']} | {r['harness']} | {r['condition']} | {r['n']} | "
            f"{r['success_rate']:.0%} | {r['cost_usd']:.4f} | {d} | {r['cache_hit_rate']:.0%} | "
            f"{r['api_calls']:.1f} | {r['peak_context']:,.0f} | {r['local_saved']:,.0f} | "
            f"{r['debt_tokens']:,.0f} | {r['expands']:.1f} | {r['wall_s']:.1f} |")
    return "\n".join(out) + "\n"
