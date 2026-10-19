"""Per-run metrics from gateway telemetry and adapter events (plan §7.3).

Everything here is computed from the shared store, so native, third-party and Prism
optimizations get identical accounting.
"""

from __future__ import annotations

import itertools
import statistics
from typing import Any

# What Claude Code shows the model for an output it persisted natively: a ~2KB preview plus the
# file path (chars/4). Savings on such outputs are measured against this, not the full file.
from prism.adapters.claude_code.hook import NATIVE_PREVIEW_TOKENS
from prism.core.store import Store

MAX_GAP_S = 300  # well under the 5-minute cache TTL's worst case
# Harness tools that start a subagent with its own context. Whether the agent spawns one is its
# own choice and dominates some tasks' cost (repo_qa: ~$0.09 without, ~$0.20 with).
SUBAGENT_TOOLS = ("Agent", "Task")


def subagent_calls(tool_calls: list[dict[str, Any]]) -> int:
    return sum(1 for e in tool_calls if e["data"].get("tool") in SUBAGENT_TOOLS)


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def run_metrics(store: Store, run_id: str) -> dict[str, Any]:
    reqs = store.requests(run_id)
    ok = [r for r in reqs if r["status"] == 200]
    tok = {k: sum(r[k] or 0 for r in ok) for k in
           ("input_tokens", "cache_write_5m", "cache_write_1h", "cache_read", "output_tokens")}
    total_in = tok["input_tokens"] + tok["cache_write_5m"] + tok["cache_write_1h"] + tok["cache_read"]
    priced = [r["cost_usd"] for r in ok if r["cost_usd"] is not None]
    lat = [r["latency_ms"] for r in ok if r["latency_ms"] is not None]
    peak = max((r["input_tokens"] + r["cache_write_5m"] + r["cache_write_1h"] + r["cache_read"]
                for r in ok), default=0)
    workers = [r for r in ok if r["role"] == "worker"]
    ts = sorted(r["ts"] for r in reqs if r["ts"] is not None)
    # A long gap (machine asleep, stalled harness) expires the prompt cache and invalidates the
    # run's cost; the report excludes runs whose gap exceeds MAX_GAP_S.
    max_gap = max((b - a for a, b in itertools.pairwise(ts)), default=0.0)
    by_model: dict[str, int] = {}
    for r in ok:
        by_model[r["model"]] = by_model.get(r["model"], 0) + 1

    ev = store.events(run_id)
    kinds: dict[str, list[dict]] = {}
    for e in ev:
        kinds.setdefault(e["kind"], []).append(e)
    result_tokens = {e["data"].get("call_id"): e["data"].get("tokens") or 0
                     for e in kinds.get("tool_result", [])}

    def tsum(kind: str, field_a: str, field_b: str) -> int:
        return sum((e["data"].get(field_a) or 0) - (e["data"].get(field_b) or 0)
                   for e in kinds.get(kind, []))

    saved_transform = tsum("transform", "tokens_before", "tokens_after")
    saved_cache = sum((e["data"].get("tokens_before") or 0) - (e["data"].get("tokens_after") or 0)
                      for e in kinds.get("cache_hit", []) if "tokens_before" in e["data"])
    saved_mask = sum(e["data"].get("tokens_saved") or 0 for e in kinds.get("mask_run", []))
    claimed = saved_transform + saved_cache + saved_mask
    # The same transforms against what the harness alone would have shown. Negative when Prism's
    # rewrite is larger than the native preview it replaced.
    persisted_ids = {e["data"].get("call_id") for e in kinds.get("tool_result", [])
                     if e["data"].get("native_persisted")}
    saved_vs_native = sum(
        (min(e["data"].get("tokens_before") or 0, NATIVE_PREVIEW_TOKENS)
         if e["data"].get("call_id") in persisted_ids else (e["data"].get("tokens_before") or 0))
        - (e["data"].get("tokens_after") or 0) for e in kinds.get("transform", []))

    expand_tokens = sum(e["data"].get("tokens") or 0 for e in kinds.get("expand", []))
    reread_tokens = sum(result_tokens.get(e["data"].get("call_id"), 0) for e in kinds.get("reread", []))
    # Harness-native offloading (Claude Code's persisted outputs) has recovery debt too.
    native_tokens = sum(result_tokens.get(e["data"].get("call_id"), 0)
                        for e in kinds.get("native_expand", []))
    native_persisted = sum(1 for e in kinds.get("tool_result", []) if e["data"].get("native_persisted"))
    debt = expand_tokens + reread_tokens
    hook_ms = [e["data"].get("ms") or 0 for e in kinds.get("hook_overhead", [])]
    by_module: dict[str, int] = {}
    for e in kinds.get("transform", []):
        by_module[e["module"]] = by_module.get(e["module"], 0) + 1

    return {
        "api_calls": len(ok),
        "api_errors": len(reqs) - len(ok),
        "calls_by_model": by_model,
        "cost_usd": round(sum(priced), 6),
        "unpriced_calls": len(ok) - len(priced),
        "worker_calls": len(workers),
        "worker_cost_usd": round(sum(r["cost_usd"] or 0 for r in workers), 6),
        **tok,
        "total_input_tokens": total_in,
        "peak_context_tokens": peak,
        "cache_hit_rate": round(tok["cache_read"] / total_in, 4) if total_in else None,
        "api_latency_ms_sum": round(sum(lat), 1),
        "api_latency_ms_p50": _pct(lat, 0.5),
        "api_latency_ms_p95": _pct(lat, 0.95),
        "max_request_gap_s": round(max_gap, 1),
        "tool_calls": len(kinds.get("tool_call", [])),
        "subagents": subagent_calls(kinds.get("tool_call", [])),
        "transforms": by_module,
        "local_tokens_saved": claimed,
        "local_saved_by_kind": {"transform": saved_transform, "cache": saved_cache, "mask": saved_mask},
        "transform_saved_vs_native": saved_vs_native,
        "mask_runs": len(kinds.get("mask_run", [])),
        "cache_hits": len(kinds.get("cache_hit", [])),
        "short_circuits": len(kinds.get("short_circuit", [])),
        "expands": len(kinds.get("expand", [])),
        "expand_tokens": expand_tokens,
        "rereads": len(kinds.get("reread", [])),
        "reread_tokens": reread_tokens,
        "recovery_debt_tokens": debt,
        "native_persisted_outputs": native_persisted,
        "native_expands": len(kinds.get("native_expand", [])),
        "native_debt_tokens": native_tokens,
        "debt_ratio": round(debt / claimed, 4) if claimed else None,
        "hook_overhead_ms_sum": round(sum(hook_ms), 1),
        "hook_overhead_ms_median": statistics.median(hook_ms) if hook_ms else None,
        "adapter_errors": len(kinds.get("adapter_error", [])) + len(kinds.get("gateway_error", [])),
        "modules_unavailable": sorted({e["module"] for e in kinds.get("module_unavailable", [])}),
    }
