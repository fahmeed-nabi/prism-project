"""Measured inputs for the Planner's cost model (plan §6.3), calibrated from PrismBench runs.

For every (module, content class) the modules acted on, from the shared store:
  ratio          tokens after / tokens before the module's rewrite
  p_expand       share of rewrites the agent later expanded or re-read
  expand_tokens  tokens recovered per expanded rewrite
  expand_calls   extra tool calls per expanded rewrite (each is one more main-model turn)
plus, for outputs the harness persisted natively and Prism left alone, how often and how much
the agent read the full output back, the worker model's cost per input token (M3), and the
mean number of main-model calls still to come after a tool result (the horizon over which kept
tokens are re-read from cache).

``leave`` (the Planner's v3 option, F25): for every large output that no module rewrote, the
same three recovery numbers, measured the same way as a module's ``reread`` (a later call with
the same source key). Agents re-read documents and re-run commands whether or not Prism touched
the output, so a module's p_expand alone overstates the recovery its rewrite causes; pricing
leave's own re-reads charges each module only for the excess. Outputs the harness persisted are
the ``native`` population instead, and outputs that a module could not have taken (below
``LEAVE_MIN_TOKENS``, failed, Prism's own tools) are left out, so leave is measured on the
outputs the Planner actually decides on.

``expand_ratio`` (the Planner's ``relative_expand`` option, F36): the recovered tokens as a share
of the output they came from, beside the absolute mean. Recovery scales with what was hidden; a
25K-token diff and a 3K-token one pooled in one class share an absolute mean but not a ratio.

``outcomes`` (the Planner's ``outcome_priors`` option, F37): per (module, class), the measured
end-to-end effect of the module on the class. A run's effect is its cost minus its paired
baseline's (same task and rep; the same-time baseline where there is one, ``conditions.
baseline_of``), attributed to the (module, class) pairs rewritten in the run by their share of
the rewritten tokens, and expressed per million tokens rewritten (a ratio of means over runs,
with a bootstrap standard error). This is what the token accounting estimates; measured, it
carries whatever the accounting misses (turns the agent adds or saves, its paging behaviour).

``p_fail`` (the Planner's ``failure_usd`` option, F30): the share of runs that ended with a wrong
answer among the runs in which a module rewrote an output of that class, and among the runs in
which an output of that class was left alone. A wrong answer is a run-level outcome (from the
bench's ``results.jsonl`` next to the store, or a ``run_end`` event), so it is attributed to
every (module, class) that acted in the run; ``n_fail`` counts runs, not outputs. ``run_usd``,
the mean cost of a run, is the suggested price of a wrong answer: the run's spend is lost.

A rewrite of an output that read back a persisted file (a ``native_expand`` call) is counted
under the content class ``readback`` instead of its own class (the Planner's v2 option); before
v2 such read-backs counted as docs, since Claude Code persists outputs as ``.txt`` files.
``exclude`` leaves runs out by run id, e.g. a task's runs for out-of-sample priors.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from prism.bench.conditions import baseline_of
from prism.core.store import Store
from prism.core.types import ToolCall, classify_tool
from prism.modules.m3_delegate import content_class

DEFAULT_PATH = Path(__file__).with_name("priors_default.json")
LEAVE_MIN_TOKENS = 2000  # the output modules' thresholds: smaller outputs are never decided on


@dataclass
class Prior:
    ratio: float = 0.3
    p_expand: float = 0.5
    expand_tokens: float = 4000.0
    expand_calls: float = 2.0
    n: int = 0
    p_fail: float = 0.0  # share of runs with a wrong answer
    n_fail: int = 0  # runs that share was measured on
    expand_ratio: float = 0.0  # tokens recovered per expanded rewrite, as a share of the output


@dataclass
class Outcome:
    """A module's measured end-to-end effect on a class: the paired change in a run's cost
    against its baseline, attributed to the module's rewrites of that class by their share of
    the run's rewritten tokens, per million tokens rewritten (ratio of means over runs, with a
    bootstrap standard error)."""

    usd_per_mtok: float = 0.0
    se_per_mtok: float = 0.0
    runs: int = 0
    tokens: float = 0.0


@dataclass
class Priors:
    options: dict[str, dict[str, Prior]] = field(default_factory=dict)  # module -> class -> prior
    native: dict[str, Prior] = field(default_factory=dict)  # class -> leaving a persisted output
    leave: dict[str, Prior] = field(default_factory=dict)  # class -> leaving an output alone
    outcomes: dict[str, dict[str, Outcome]] = field(default_factory=dict)  # module -> class
    worker_usd_per_token: float = 0.3e-6
    worker_seconds: float = 15.0
    remaining_calls: float = 3.0
    run_usd: float = 0.0  # mean cost of a run: the suggested price of a wrong answer
    source: str = "defaults"

    def get_outcome(self, module: str, cls: str) -> Outcome | None:
        """The measured effect of ``module`` on ``cls``, or None: outcomes are never borrowed
        across classes, since a module's effect per class is the whole point of them."""
        return self.outcomes.get(module, {}).get(cls)

    def get(self, module: str, cls: str, strict: bool = False) -> Prior:
        """The prior for ``module`` on ``cls``; else the module's average over all classes, or
        (``strict``) an unmeasured prior (n = 0) that carries only that average's ratio and
        failure rate."""
        by_cls = self.options.get(module, {})
        if cls in by_cls:
            return by_cls[cls]
        avg = by_cls.get("*") or Prior()
        return Prior(ratio=avg.ratio, p_expand=1.0, expand_tokens=0.0, expand_calls=0.0,
                     n=0, p_fail=avg.p_fail, n_fail=0) if strict else avg

    def get_native(self, cls: str) -> Prior:
        return self.native.get(cls) or self.native.get("*") or Prior(ratio=1.0, p_expand=0.5)

    def get_leave(self, cls: str, strict: bool = False) -> Prior:
        """Leaving an output of ``cls`` alone; else the average over all classes, or (``strict``)
        no recovery at all: without evidence the no-op is not charged."""
        if cls in self.leave:
            return self.leave[cls]
        unmeasured = Prior(ratio=1.0, p_expand=0.0, expand_tokens=0.0, expand_calls=0.0, n=0)
        return unmeasured if strict else self.leave.get("*", unmeasured)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path | None = None) -> Priors:
        """From ``path``, or a priors file shipped with the package (a bare file name)."""
        p = Path(path) if path else DEFAULT_PATH
        if not p.is_file() and (DEFAULT_PATH.parent / p.name).is_file() and p.name == str(path):
            p = DEFAULT_PATH.parent / p.name
        if not p.is_file():
            return cls()
        d = json.loads(p.read_text(encoding="utf-8"))
        return cls(options={m: {c: Prior(**v) for c, v in by.items()} for m, by in d["options"].items()},
                   native={c: Prior(**v) for c, v in d["native"].items()},
                   leave={c: Prior(**v) for c, v in d.get("leave", {}).items()},
                   outcomes={m: {c: Outcome(**v) for c, v in by.items()}
                             for m, by in d.get("outcomes", {}).items()},
                   worker_usd_per_token=d["worker_usd_per_token"],
                   worker_seconds=d.get("worker_seconds", 15.0),
                   remaining_calls=d["remaining_calls"], run_usd=d.get("run_usd", 0.0),
                   source=d.get("source", str(p)))


def outcomes(store_path: Path) -> dict[str, bool]:
    """``{run_id: answered correctly}`` for the store's runs: from the bench's ``results.jsonl``
    beside it (aborted runs have no outcome), else from ``run_end`` events."""
    out: dict[str, bool] = {}
    results = store_path.parent / "results.jsonl"
    if results.is_file():
        for line in results.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("run_id") and not r.get("aborted") and "success" in r:
                out[r["run_id"]] = bool(r["success"])
    st = Store(store_path)
    for run_id, data in st._conn().execute("SELECT run_id, data FROM events WHERE kind='run_end'"):
        d = json.loads(data)
        if run_id not in out and not d.get("aborted") and "success" in d:
            out[run_id] = bool(d["success"])
    return out


def _fail_rate(rows: list[bool]) -> tuple[float, int]:
    return (round(sum(1 for ok in rows if not ok) / len(rows), 4), len(rows)) if rows else (0.0, 0)


def run_records(store_path: Path) -> dict[str, dict]:
    """``{run_id: {task, condition, rep, cost}}`` from the bench's ``results.jsonl``."""
    out: dict[str, dict] = {}
    results = store_path.parent / "results.jsonl"
    if not results.is_file():
        return out
    for line in results.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("run_id") and not r.get("aborted") and "metrics" in r:
            out[r["run_id"]] = {"task": r["task"], "condition": r["condition"], "rep": r["rep"],
                                "cost": r["metrics"]["cost_usd"]}
    return out


def _outcome(rows: list[tuple[float, float]], resamples: int = 500) -> Outcome:
    """Ratio of means over runs of (attributed delta $, tokens rewritten), per million tokens,
    with a bootstrap standard error."""
    import random

    def rate(rs: list[tuple[float, float]]) -> float:
        tok = sum(t for _, t in rs)
        return sum(d for d, _ in rs) / tok * 1e6 if tok else 0.0

    rng = random.Random(0)
    boots = [rate(rng.choices(rows, k=len(rows))) for _ in range(resamples)] if len(rows) > 1 else []
    return Outcome(usd_per_mtok=round(rate(rows), 2),
                   se_per_mtok=round(statistics.pstdev(boots), 2) if boots else 0.0,
                   runs=len(rows), tokens=round(sum(t for _, t in rows)))


def call_from_source(source: str) -> ToolCall:
    """Rebuild enough of a ToolCall from an artifact's source key to classify its content."""
    prefix, _, rest = source.partition(":")
    if prefix == "read":
        return ToolCall("Read", {"file_path": rest}, "", "read")
    if prefix == "shell":
        return ToolCall("Bash", {"command": rest}, "", "shell")
    return ToolCall(prefix, {}, "", classify_tool(prefix))


def _summarize(rows: list[dict]) -> Prior:
    expanded = [r for r in rows if r["debt_tokens"] > 0 or r["calls"] > 0]
    return Prior(
        ratio=round(statistics.fmean(r["after"] / r["before"] for r in rows), 4),
        p_expand=round(len(expanded) / len(rows), 4),
        expand_tokens=round(statistics.fmean(r["debt_tokens"] for r in expanded), 1) if expanded else 0.0,
        expand_calls=round(statistics.fmean(r["calls"] for r in expanded), 2) if expanded else 0.0,
        n=len(rows),
        expand_ratio=round(statistics.fmean(r["debt_tokens"] / r["before"] for r in expanded), 4)
        if expanded else 0.0)


def _is_prism_tool(tool: str) -> bool:
    return tool.startswith("prism_") or "__prism__" in tool


def _left_alone(ev: list[dict], results: dict, readbacks: set) -> list[tuple[str, dict]]:
    """``(content class, row)`` for every decidable output no module rewrote, with the re-reads
    of its source (later calls with the same source key) as its recovery."""
    calls = {e["data"].get("call_id"): e for e in ev if e["kind"] == "tool_call"}
    transformed = {e["data"].get("call_id") for e in ev if e["kind"] == "transform"}
    by_source: dict[str, list[dict]] = defaultdict(list)
    for c in calls.values():
        if c["data"].get("source"):
            by_source[c["data"]["source"]].append(c)
    out = []
    for cid, r in results.items():
        d, call = r["data"], calls.get(cid)
        if call is None or not call["data"].get("source") or cid in transformed:
            continue
        if ((d.get("tokens") or 0) < LEAVE_MIN_TOKENS or d.get("failed")
                or d.get("native_persisted") or _is_prism_tool(d.get("tool") or "")):
            continue
        src = call["data"]["source"]
        later = [c for c in by_source[src] if c["id"] > call["id"] and c["data"].get("call_id") != cid]
        toks = sum((results.get(c["data"].get("call_id"), {}).get("data") or {}).get("tokens") or 0
                   for c in later)
        cls = "readback" if cid in readbacks else content_class(call_from_source(src), "")
        out.append((cls, {"before": d["tokens"], "after": d["tokens"], "debt_tokens": toks,
                          "calls": len(later)}))
    return out


def calibrate(stores: list[str | Path], exclude: Callable[[str], bool] | None = None) -> Priors:
    """Build priors from every run in the given PrismBench stores (``prism.sqlite``)."""
    by_option: dict[tuple[str, str], list[dict]] = defaultdict(list)
    by_native: dict[str, list[dict]] = defaultdict(list)
    by_leave: dict[str, list[dict]] = defaultdict(list)
    # run outcomes per (module or "leave", class or "*"): a run counts once per key it touched
    fails: dict[tuple[str, str], list[bool]] = defaultdict(list)
    # end-to-end effects: per (module, class), (attributed delta $, tokens rewritten) per run
    effects: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    run_costs: list[float] = []
    worker_usd = worker_tokens = 0.0
    worker_ms: list[float] = []
    remaining: list[int] = []
    for path in stores:
        st = Store(Path(path))
        known = outcomes(Path(path))
        records = run_records(Path(path))
        base_cost = {(r["task"], r["condition"], r["rep"]): r["cost"] for r in records.values()}
        conditions = {r["condition"] for r in records.values()}
        for (run_id,) in st._conn().execute("SELECT run_id FROM runs").fetchall():
            if exclude is not None and exclude(run_id):
                continue
            ev = st.events(run_id)
            reqs = [r for r in st.requests(run_id) if r["status"] == 200]
            mains = sorted(r["ts"] for r in reqs if r["role"] == "main")
            worker_usd += sum(r["cost_usd"] or 0 for r in reqs if r["role"] == "worker")
            if run_id in known:
                run_costs.append(sum(r["cost_usd"] or 0 for r in reqs))
            touched: set[tuple[str, str]] = set()
            rewritten: dict[tuple[str, str], float] = defaultdict(float)  # tokens per (module, class)
            results = {e["data"].get("call_id"): e for e in ev if e["kind"] == "tool_result"}
            for e in results.values():
                remaining.append(sum(1 for t in mains if t > e["ts"]))
            # recovery per ref: expand events (prism_expand) and re-reads of the same content
            calls: dict[str, int] = defaultdict(int)
            debt: dict[str, float] = defaultdict(float)
            for e in ev:
                if e["kind"] == "expand":
                    calls[e["data"]["ref"]] += 1
                    debt[e["data"]["ref"]] += e["data"].get("tokens") or 0
                elif e["kind"] == "reread":
                    toks = (results.get(e["data"].get("call_id"), {}).get("data") or {}).get("tokens") or 0
                    for ref in e["data"].get("refs", []):
                        calls[ref] += 1
                        debt[ref] += toks
            readbacks = {e["data"].get("call_id") for e in ev if e["kind"] == "native_expand"}
            for cls, row in _left_alone(ev, results, readbacks):
                by_leave[cls].append(row)
                touched |= {("leave", cls), ("leave", "*")}
            for e in ev:
                if e["kind"] != "transform" or not e["data"].get("tokens_before"):
                    continue
                d, ref = e["data"], e["data"].get("ref")
                art = st.get_artifact(ref) if ref else None
                cls = d.get("content_class") if e["module"] == "m3_delegate" else None
                if cls is None:
                    cls = content_class(call_from_source(art["source"]), art["content"]) if art else "other"
                if e["module"] == "m3_delegate":
                    worker_tokens += d["tokens_before"]
                    if d.get("worker_ms"):
                        worker_ms.append(d["worker_ms"])
                if d.get("call_id") in readbacks:
                    cls = "readback"
                by_option[(e["module"], cls)].append({
                    "before": d["tokens_before"], "after": d["tokens_after"],
                    "debt_tokens": debt.get(ref, 0.0), "calls": calls.get(ref, 0)})
                touched |= {(e["module"], cls), (e["module"], "*")}
                rewritten[(e["module"], cls)] += d["tokens_before"]
            if run_id in known:
                for key in touched:
                    fails[key].append(known[run_id])
            rec = records.get(run_id)
            if rec and rewritten:
                paired = base_cost.get((rec["task"], baseline_of(rec["condition"], conditions), rec["rep"]))
                if paired is not None:
                    delta, total = rec["cost"] - paired, sum(rewritten.values())
                    for key, tok in rewritten.items():
                        effects[key].append((delta * tok / total, tok))
            # native offload left alone: did the agent read the persisted file back?
            native_reads = [e for e in ev if e["kind"] == "native_expand"]
            transformed = {e["data"].get("call_id") for e in ev if e["kind"] == "transform"}
            for cid, e in results.items():
                if not e["data"].get("native_persisted") or cid in transformed:
                    continue
                later = [n for n in native_reads if n["ts"] > e["ts"]]
                toks = sum((results.get(n["data"].get("call_id"), {}).get("data") or {}).get("tokens") or 0
                           for n in later)
                by_native[e["data"].get("tool_kind") or "*"].append({
                    "before": max(e["data"].get("tokens") or 1, 1), "after": 575,
                    "debt_tokens": toks, "calls": len(later)})
    options: dict[str, dict[str, Prior]] = defaultdict(dict)
    for (module, cls), rows in by_option.items():
        options[module][cls] = _summarize(rows)
    for module in {m for m, _ in by_option}:
        options[module]["*"] = _summarize([r for (m, _), rs in by_option.items() if m == module for r in rs])
    native = {k: _summarize(v) for k, v in by_native.items()}
    if by_native:
        native["*"] = _summarize([r for rs in by_native.values() for r in rs])
    leave = {k: _summarize(v) for k, v in by_leave.items()}
    if by_leave:
        leave["*"] = _summarize([r for rs in by_leave.values() for r in rs])
    for module, by_cls in [*options.items(), ("leave", leave)]:
        for cls, prior in by_cls.items():
            prior.p_fail, prior.n_fail = _fail_rate(fails.get((module, cls), []))
    measured: dict[str, dict[str, Outcome]] = defaultdict(dict)
    for (module, cls), rows in effects.items():
        measured[module][cls] = _outcome(rows)
    return Priors(options=dict(options), native=native, leave=leave, outcomes=dict(measured),
                  worker_usd_per_token=round(worker_usd / worker_tokens, 10) if worker_tokens else 0.3e-6,
                  worker_seconds=round(statistics.fmean(worker_ms) / 1000, 1) if worker_ms else 15.0,
                  remaining_calls=round(statistics.fmean(remaining), 2) if remaining else 3.0,
                  run_usd=round(statistics.fmean(run_costs), 4) if run_costs else 0.0,
                  source=", ".join(str(s) for s in stores))
