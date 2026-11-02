"""Replay logged Planner decisions under other priors or options (plan §6.4).

Every ``plan`` event holds what the Planner priced: output size, content class, the harness's
preview size, the eligible modules and (from v2) the prices. Replaying prices the same decision
again, without running the agent, so two questions can be asked of decisions already made:

  * out of sample: would the choice change with priors calibrated without the task's own runs
    (leave-one-task-out)? The default priors come from the same eight tasks the Planner is
    evaluated on, so agreement here is what makes its live results more than a fit.
  * what a planner variant would have done differently (``readback``, ``tie_margin``).

Agreement is about decisions, not dollars: a changed decision's cost needs a live run.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from prism.core.store import Store
from prism.modules.m3_delegate import content_class
from prism.planner.planner import Planner, Prices, replay
from prism.planner.priors import calibrate, call_from_source


@dataclass
class Decision:
    run_id: str
    task: str
    plan: dict[str, Any]
    prices: Prices
    readback: bool

    @property
    def chosen(self) -> str:
        """What the Planner chose; for an idle Planner (the C11_planner_idle control, which
        prices and logs but never applies), what it would have chosen."""
        if self.plan.get("idle"):
            return self.plan.get("would") or self.plan["chosen"]
        return self.plan["chosen"]


@dataclass
class TaskReplay:
    task: str
    decisions: int = 0
    agree: int = 0
    logged: Counter = field(default_factory=Counter)
    changed: list[tuple[Decision, str]] = field(default_factory=list)


def task_of(run_id: str) -> str:
    return run_id.split(".", 1)[0]


def reclassify(plan: dict[str, Any], source: str | None) -> dict[str, Any]:
    """The decision's content class under the current rules. A class added after the decision
    was logged (``diff``, F36) applies retroactively, from the call's source key; the logged class
    stays when the rules give only the fallback, since the source key carries no content to sniff."""
    if not source:
        return plan
    cls = content_class(call_from_source(source), "")
    logged = plan.get("base_class", plan["content_class"])
    return {**plan, "base_class": cls} if cls != "other" and cls != logged else plan


def decisions(store_path: str | Path, condition: str = "") -> Iterator[Decision]:
    """Every plan event in the store, in run order (``condition``: only runs named with it)."""
    st = Store(Path(store_path))
    for (run_id,) in st._conn().execute("SELECT run_id FROM runs ORDER BY rowid").fetchall():
        if condition and f".{condition}." not in run_id:
            continue
        ev = st.events(run_id)
        readbacks = {e["data"].get("call_id") for e in ev if e["kind"] == "native_expand"}
        sources = {e["data"].get("call_id"): e["data"].get("source") for e in ev if e["kind"] == "tool_call"}
        session = SimpleNamespace(store=st, run_id=run_id)
        for e in ev:
            if e["kind"] != "plan":
                continue
            d = reclassify(e["data"], sources.get(e["data"].get("call_id")))
            pr = Prices(**d["prices"]) if d.get("prices") else Prices.for_session(session, e["ts"])
            if not pr.turn_usd:  # logged before turns were measured: from the telemetry
                pr = replace(pr, turn_usd=Prices.for_session(session, e["ts"]).turn_usd)
            yield Decision(run_id, task_of(run_id), d, pr,
                           bool(d.get("readback")) or d.get("call_id") in readbacks)


def compare(decs: list[Decision], planner_for: Callable[[str], Planner]) -> dict[str, TaskReplay]:
    """Replay each decision with the planner for its task; count agreement with the logged choice."""
    out: dict[str, TaskReplay] = defaultdict(lambda: TaskReplay(""))
    for d in decs:
        planner = planner_for(d.task)
        new = planner.choice(replay(d.plan, planner, d.prices, d.readback))
        t = out[d.task]
        t.task = d.task
        t.decisions += 1
        t.logged[d.chosen] += 1
        if new == d.chosen:
            t.agree += 1
        else:
            t.changed.append((d, new))
    return dict(sorted(out.items()))


def leave_one_task_out(decs: list[Decision], stores: list[str | Path],
                       **planner_kw: Any) -> dict[str, TaskReplay]:
    cache: dict[str, Planner] = {}

    def planner_for(task: str) -> Planner:
        if task not in cache:
            cache[task] = Planner(calibrate(stores, exclude=lambda rid: task_of(rid) == task),
                                  **planner_kw)
        return cache[task]

    return compare(decs, planner_for)


def markdown(result: dict[str, TaskReplay], title: str) -> str:
    """Changes to "leave" are conservative (a forgone saving); module-to-module changes and
    changes away from "leave" act on a different belief and can add cost."""
    lines = [f"### {title}", "",
             "| task | decisions | logged choices | agree | to leave | changed |",
             "|---|---|---|---|---|---|"]
    total = agree = to_leave = 0
    for t in result.values():
        left = sum(1 for _, new in t.changed if new == "leave")
        total, agree, to_leave = total + t.decisions, agree + t.agree, to_leave + left
        logged = ", ".join(f"{k} {v}" for k, v in t.logged.most_common())
        changed = ", ".join(f"{d.plan['tool']} {d.plan.get('base_class', d.plan['content_class'])}"
                            f"{' (read-back)' if d.readback else ''} {d.plan['tokens']:,}: "
                            f"{d.chosen}→{new}" for d, new in t.changed) or "—"
        lines.append(f"| {t.task} | {t.decisions} | {logged} | {t.agree}/{t.decisions} | {left} "
                     f"| {changed} |")
    lines.append(f"| **all** | {total} | | **{agree}/{total}** | {to_leave} | |")
    return "\n".join(lines)
