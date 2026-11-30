"""The replay as one self-contained HTML file: no Python, no server, no network.

A lane's snapshot only changes when one of its requests or events comes due (or, for runs
recorded before ``run_end``, at the runner's wall time), so the page needs one frame per such
moment. The page plays them back on its own clock (``speed`` times real time), and views 2
and 3 get the overview inline.
"""

from __future__ import annotations

import json
from typing import Any

from prism.demo.feed import created, snapshot
from prism.demo.server import PAGE, Demo, label

_EPS = 1e-3  # a frame at t includes what happened at t


def frames(demo: Demo, run_id: str) -> list[list[Any]]:
    """[[t, snapshot], ...] for one recorded run, one entry per change, in time order."""
    t0 = created(demo.store, run_id)
    if t0 is None:
        raise ValueError(f"run {run_id} is not in the store")
    record = demo.records.get(run_id)
    times = {0.0} | {r["ts"] - t0 for r in demo.store.requests(run_id)} \
        | {e["ts"] - t0 for e in demo.store.events(run_id)}
    if record is not None and record.get("wall_s") is not None:
        times.add(record["wall_s"] + 1.0)
    out: list[list[Any]] = []
    last = None
    for t in sorted(x for x in times if x >= 0):
        snap = snapshot(demo.store, run_id, t + _EPS, record)
        key = json.dumps(snap, sort_keys=True)
        if key != last:
            out.append([round(t + _EPS, 3), snap])
            last = key
    return out


def export_html(demo: Demo) -> str:
    if demo.mode != "replay":
        raise ValueError("only a replay can be exported")
    state = demo.state()
    data = {"title": state["title"], "prompt": state["prompt"], "model": demo.model, "speed": demo.speed,
            "lanes": [{"condition": c, "label": label(c), "frames": frames(demo, rid)}
                      for c, rid in zip(demo.conditions, demo.run_ids)],
            "overview": demo.overview() if demo.results is not None else None}
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    page = PAGE.read_text(encoding="utf-8")
    marker = "<script>\n// Icons:"
    if marker not in page:
        raise RuntimeError("page.html changed: can't find where to inject the replay data")
    return page.replace(marker, f"<script>window.PRISM_STATIC = {blob};</script>\n{marker}", 1)
