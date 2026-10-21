"""What the demo page shows for one run, as of time ``t`` since the run started.

Everything comes from the shared store the gateway and adapters already write: requests give
the running cost and the context size, events give the agent's tool calls and Prism's
decisions. The same function serves a live run (``t`` = now) and a replay of a recorded run
(``t`` = the replay clock), so a replay looks exactly like the live run did.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from prism.core.store import Store


def outcomes(out_dir: str | Path) -> dict[str, dict[str, Any]]:
    """run_id -> result record, for runs recorded before the ``run_end`` event existed."""
    p = Path(out_dir) / "results.jsonl"
    if not p.is_file():
        return {}
    out = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        out[r["run_id"]] = r
    return out


_SAVED = re.compile(r"\S*[\\/]tool-results[\\/](\S+)")


def short_target(target: str, work: str) -> str:
    """Paths an audience can read: workspace files relative to the task, and Claude Code's
    persisted outputs as such."""
    for prefix in (work + "\\", work + "/", work.replace("\\", "/") + "/"):
        target = target.replace(prefix, "")
    return _SAVED.sub(lambda m: f"saved output {m.group(1)}", target)


def short_tool(tool: str) -> str:
    return tool.split("__")[-1] if tool.startswith("mcp__") else tool


def created(store: Store, run_id: str) -> float | None:
    row = store._conn().execute("SELECT created FROM runs WHERE run_id=?", (run_id,)).fetchone()
    return row[0] if row else None


def snapshot(store: Store, run_id: str, t: float | None = None,
             record: dict[str, Any] | None = None) -> dict[str, Any]:
    """The run as of ``t`` seconds after it started (None: everything recorded so far)."""
    t0 = created(store, run_id)
    if t0 is None:
        return {"run_id": run_id, "started": False}
    cutoff = float("inf") if t is None else t0 + t

    cost, points, peak, calls = 0.0, [[0.0, 0.0]], 0, 0
    workers: list[dict[str, Any]] = []
    for r in store.requests(run_id):
        if r["ts"] > cutoff or r["status"] != 200:
            continue
        cost += r["cost_usd"] or 0.0
        points.append([round(r["ts"] - t0, 2), round(cost, 5)])
        if r["role"] == "main":
            calls += 1
            peak = max(peak, sum(r[k] or 0 for k in ("input_tokens", "cache_write_5m",
                                                     "cache_write_1h", "cache_read")))
        elif r["role"] == "worker":
            workers.append({"ts": r["ts"], "model": r["model"], "cost": r["cost_usd"] or 0.0})

    # One tool call reads as: the call, Prism's decision on its output, then the rewrite. Prism
    # logs its decision after applying it, so decisions are placed at the output's arrival.
    end = None
    items: list[dict[str, Any]] = []
    tools: dict[str, dict[str, Any]] = {}
    work = str(Path(store.path).resolve().parent / "runs" / run_id / "work")
    for e in store.events(run_id):
        if e["ts"] > cutoff:
            continue
        d, kind, at = e["data"], e["kind"], e["ts"] - t0
        cid = d.get("call_id")
        if kind == "tool_call":
            item = {"type": "tool", "t": at, "tool": short_tool(d.get("tool") or ""),
                    "target": short_target(d.get("target") or "", work)}
            tools[cid] = item
            items.append(item)
        elif kind == "tool_result" and cid in tools:
            tools[cid].update(tokens=d.get("tokens"), persisted=bool(d.get("native_persisted")),
                              failed=bool(d.get("failed")), result_t=at)
        elif kind == "native_expand" and cid in tools:
            tools[cid]["readback"] = True
        elif kind == "plan_apply":  # decided, being applied: the full decision is logged after
            tool = tools.get(cid, {})
            items.append({"type": "pending", "t": tool.get("result_t", at) + 0.001, "call_id": cid,
                          "module": e["module"], "tokens": tool.get("tokens"),
                          "readback": bool(tool.get("readback"))})
        elif kind == "plan":
            items = [i for i in items if not (i["type"] == "pending" and i.get("call_id") == cid)]
            tool = tools.get(cid, {})
            items.append({"type": "plan", "t": tool.get("result_t", at) + 0.001, "tool": d.get("tool"),
                          "chosen": d.get("chosen"), "tokens": d.get("tokens"),
                          "content_class": d.get("content_class"), "visible": d.get("native_visible"),
                          "readback": bool(d.get("readback") or tool.get("readback")),
                          "options": [{"module": o["module"], "cost": o["cost_usd"]}
                                      for o in sorted(d.get("options", []), key=lambda o: o["cost_usd"])]})
        elif kind == "transform":
            # the worker call that produced this rewrite (M3) finished just before it
            worker = next((w for w in reversed(workers) if w["ts"] <= e["ts"]), None)
            if worker is not None and e["module"] == "m3_delegate":
                workers.remove(worker)
            items.append({"type": "transform", "t": at, "module": e["module"],
                          "before": d.get("tokens_before"),
                          "after": d.get("tokens_after"),
                          "worker": worker if e["module"] == "m3_delegate" else None})
        elif kind == "run_end":
            end = {"t": at, "success": d.get("success"), "detail": d.get("detail"),
                   "cost": d.get("cost_usd")}
    if end is None and record is not None and record.get("wall_s") is not None:
        at = record["wall_s"] + 1.0  # recorded before run_end existed: the runner's wall time
        if t is None or t >= at:
            end = {"t": at, "success": record.get("success"), "detail": record.get("check_detail"),
                   "cost": record["metrics"]["cost_usd"]}
    items.sort(key=lambda i: i["t"])
    for i in items:
        i.pop("result_t", None)
    worker_usd = sum(r["cost_usd"] or 0.0 for r in store.requests(run_id)
                     if r["role"] == "worker" and r["ts"] <= cutoff and r["status"] == 200)
    return {"run_id": run_id, "started": True, "cost": round(cost, 5), "points": points,
            "context": peak, "calls": calls, "worker_cost": round(worker_usd, 5),
            "items": items, "end": end}
