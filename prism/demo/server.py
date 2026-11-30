"""The demo: one task, run side by side with and without Prism, on a local web page.

  live    pressing Start launches the runs (one per condition) in parallel through PrismBench;
          the page follows them as the gateway and adapters record them
  replay  pressing Start plays recorded runs back at their real pace (or ``speed`` times it):
          the fallback when the room's network or the usage window can't be trusted

The page polls ``/state``; ``POST /start`` starts, ``POST /reset`` returns to the ready screen.
Nothing is loaded from the internet, so the page works offline.
"""

from __future__ import annotations

import json
import statistics
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from prism.bench.tasks import TASKS
from prism.core.store import Store
from prism.demo.feed import outcomes, snapshot

PAGE = Path(__file__).with_name("page.html")
# One line the audience can read in two seconds; the full prompt is on the page too.
TITLES = {
    "diff_review": "Find the behavior change hidden in a 3,500 line commit",
    "doc_qa": "Price a shipment using a 40,000-token tariff handbook",
    "suite_fix": "Fix three bugs behind a failing test suite with a 200KB report",
    "log_triage": "Find the deploy that caused an outage across four service logs",
    "bug_fix": "Fix the bug behind a failing test suite",
    "lock_leak": "Find the job that never released a lock, across three worker logs",
    "sla_credit": "Compute a customer's SLA credit from three contract documents",
    "api_changes": "List the public API changes between two release tags",
}
# The premise in plain words, shown in place of the agent's prompt (which the runs used verbatim).
SUMMARIES = {
    "diff_review": "Here is a 3,500 line code diff. I asked the agent to find the one change that alters "
                   "how the code behaves.",
}


def label(condition: str) -> str:
    """Every C0 condition (the baseline and its same-time rechecks) is the unmodified harness."""
    return "Claude Code" if condition.startswith("C0_") else "Claude Code + Prism"


@dataclass
class Demo:
    task: str
    conditions: list[str]
    store: Store
    mode: str = "replay"  # live | replay
    run_ids: list[str] = field(default_factory=list)  # replay: the recorded runs, per condition
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    speed: float = 1.0
    out: Path | None = None  # live: the bench out dir
    mock: bool = False
    model: str = "claude-sonnet-4-6"
    started_at: float | None = None
    threads: list[threading.Thread] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    results: list[Path] | None = None  # bench out dirs for the benchmark view
    planner: str = "C7_planner"  # the Planner version the benchmark view shows
    _overview: dict[str, Any] | None = None

    def overview(self) -> dict[str, Any]:
        if self._overview is None:
            from prism.demo.overview import overview

            self._overview = overview(self.results, self.planner)
        return self._overview

    # -- control --------------------------------------------------------------------------------
    def start(self) -> None:
        if self.started_at is not None:
            return
        self.started_at = time.time()
        if self.mode == "live":
            self.threads = [threading.Thread(target=self._run, args=(c,), daemon=True)
                            for c in self.conditions]
            for th in self.threads:
                th.start()

    def reset(self) -> None:
        if self.mode == "live" and any(th.is_alive() for th in self.threads):
            return  # runs in flight can't be recalled
        self.started_at, self.errors = None, []

    def _run(self, condition: str) -> None:
        from prism.bench.runner import Bench, RunSpec

        try:
            Bench(self.out, mock=self.mock).run(RunSpec(self.task, condition, model=self.model))
        except Exception as e:  # noqa: BLE001 - shown on the page instead of killing the server
            self.errors.append(f"{condition}: {e!r}")

    # -- state ----------------------------------------------------------------------------------
    def _live_run_id(self, condition: str) -> str | None:
        row = self.store._conn().execute(
            "SELECT run_id FROM runs WHERE run_id LIKE ? AND created >= ? ORDER BY created DESC",
            (f"{self.task}.{condition}.%", (self.started_at or 0) - 1)).fetchone()
        return row[0] if row else None

    def state(self) -> dict[str, Any]:
        elapsed = None if self.started_at is None else (time.time() - self.started_at) * (
            self.speed if self.mode == "replay" else 1.0)
        lanes = []
        for i, cond in enumerate(self.conditions):
            lane: dict[str, Any] = {"condition": cond, "label": label(cond), "started": False}
            if self.started_at is not None:
                rid = self.run_ids[i] if self.mode == "replay" else self._live_run_id(cond)
                if rid:
                    lane.update(snapshot(self.store, rid, elapsed if self.mode == "replay" else None,
                                         self.records.get(rid)))
                    lane["label"] = label(cond)
            lanes.append(lane)
        task = TASKS[self.task]()
        return {"mode": self.mode, "task": self.task, "title": TITLES.get(self.task, self.task),
                "prompt": SUMMARIES.get(self.task, task.prompt), "model": self.model, "speed": self.speed,
                "started": self.started_at is not None, "elapsed": elapsed, "lanes": lanes,
                "errors": self.errors}

    # -- construction ---------------------------------------------------------------------------
    @classmethod
    def replay(cls, source: str | Path, task: str, conditions: list[str], rep: int | None = None,
               speed: float = 1.0) -> Demo:
        """Recorded runs from a bench out dir. Without ``rep``, the rep whose Prism-side cost is
        closest to that condition's median, so the replay is typical rather than the best case."""
        records = outcomes(source)
        ok = [r for r in records.values() if r["task"] == task and not r.get("aborted")]
        by = {(r["condition"], r["rep"]): r for r in ok}
        if rep is None:
            costs = {r["rep"]: r["metrics"]["cost_usd"] for r in ok if r["condition"] == conditions[-1]}
            if not costs:
                raise ValueError(f"no recorded {task} runs for {conditions[-1]} in {source}")
            med = statistics.median(costs.values())
            rep = min((k for k in costs if all((c, k) in by for c in conditions)),
                      key=lambda k: abs(costs[k] - med))
        missing = [c for c in conditions if (c, rep) not in by]
        if missing:
            raise ValueError(f"no recorded {task} rep {rep} for {missing} in {source}")
        return cls(task, conditions, Store(Path(source) / "prism.sqlite"), "replay",
                   [by[(c, rep)]["run_id"] for c in conditions], records, speed)

    @classmethod
    def live(cls, out: str | Path, task: str, conditions: list[str], mock: bool = False,
             model: str = "claude-sonnet-4-6") -> Demo:
        out = Path(out).resolve()
        out.mkdir(parents=True, exist_ok=True)
        return cls(task, conditions, Store(out / "prism.sqlite"), "live", out=out, mock=mock,
                   model=model)


def make_server(demo: Demo, host: str = "127.0.0.1", port: int = 8800) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html"):
                self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/state":
                self._send(200, json.dumps(demo.state()).encode(), "application/json")
            elif self.path == "/overview":
                self._send(200, json.dumps(demo.overview()).encode(), "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:
            if self.path == "/start":
                demo.start()
            elif self.path == "/reset":
                demo.reset()
            else:
                self._send(404, b"not found", "text/plain")
                return
            self._send(200, b"{}", "application/json")

        def log_message(self, *args: Any) -> None:  # keep the presenter's terminal quiet
            pass

    return ThreadingHTTPServer((host, port), Handler)
