"""The Planner (plan §6): priced choice among output modules, calibrated from measured runs."""

import pytest

from prism.core.runtime import Runtime
from prism.core.types import Capability, ToolCall, ToolResult
from prism.planner.planner import Planner, Prices, upper_bound
from prism.planner.priors import Outcome, Prior, Priors, calibrate
from prism.planner.replay import compare, decisions

ALL = set(Capability)


def words(n_tokens: int, line: str = "the rate table lists zone surcharges for each tier") -> str:
    out, size = [], 0
    while size < n_tokens * 4:
        out.append(line)
        size += len(line) + 1
    return "\n".join(out)


class Stub:
    def __init__(self, name, eligible=True, declines=False):
        self.name, self._eligible, self.declines = name, eligible, declines
        self.planner_role = "transform"
        self.calls = 0

    def eligible(self, res, s):
        return self._eligible

    def on_tool_result(self, res, s):
        self.calls += 1
        return None if self.declines else ToolResult(res.call, f"[{self.name}]", res.is_error)


@pytest.fixture
def session(make_session, store):
    s = make_session()
    store.log_request(s.run_id, role="main", model="claude-sonnet-4-6", status=200, input_tokens=3,
                      cache_write_5m=0, cache_write_1h=2000, cache_read=38000, output_tokens=200,
                      cost_usd=0.02)
    return s


def res_for(tool, args, kind, text, meta=None):
    return ToolResult(ToolCall(tool, args, "c1", kind), text, False, meta=meta or {})


class DelegateStub(Stub):
    """M3's real eligibility (bulk comprehension only), without the worker call."""

    def eligible(self, res, s):
        from prism.modules.m3_delegate import Delegate

        return Delegate().decide(res, s)[0]


MODULES = [Stub("m1b_pd_out"), DelegateStub("m3_delegate"), Stub("m4_offload")]


V4 = {"priors": "priors_v4.json", "readback": True, "pessimism": 1.0, "tie_margin": 0.05,
      "leave_debt": True, "relative_expand": True, "measured_turn": True}  # C10 (conditions.PLANNER)


@pytest.mark.parametrize(("res", "winner", "cfg"), [
    # long prose -> delegate (F18: doc_qa)
    (res_for("Read", {"file_path": "/w/handbook/tariff.md"}, "read", words(15000)), "m3_delegate", {}),
    # grep over logs -> offload (F18: log_triage)
    (res_for("Bash", {"command": "grep -n config logs/api.log"}, "shell", words(3000)), "m4_offload", {}),
    # a data-heavy source file -> PD-Out (F18: suite_fix)
    (res_for("Read", {"file_path": "/w/tests/test_intake.py"}, "read", words(9000)), "m1b_pd_out", {}),
    # a large diff the harness already offloaded -> leave it (F20/F22/F36: diff_review). The v1
    # priors have no diff class (it was "other", and borrowed) and price recovery size-blind; v4
    (res_for("Bash", {"command": "git diff HEAD~1 HEAD"}, "shell", words(25000),
             {"native_visible_tokens": 575}), "leave", V4),
    # failing tests, natively offloaded under the wrapper -> PD-Out, not offload (F21: bug_fix)
    (res_for("Bash", {"command": "python -m unittest discover -s tests"}, "shell", words(10000),
             {"native_visible_tokens": 575}), "m1b_pd_out", {}),
])
def test_measured_priors_pick_the_full_matrix_winner(session, res, winner, cfg):
    planner = Planner(Priors.load(cfg.get("priors")), **{k: v for k, v in cfg.items() if k != "priors"})
    _, opts = planner.options(res, session, [m for m in MODULES if m.eligible(res, session)])
    assert planner.choice(opts) == winner, [o.as_dict() for o in opts]


def test_prices_follow_the_run(session, store):
    pr = Prices.for_session(session)
    assert pr.write_mult == 2.0 and pr.context == 40003  # 1-hour cache writes, last request size
    assert pr.p_in == pytest.approx(3e-6) and pr.p_read == pytest.approx(0.3e-6)
    assert pr.turn_usd == pytest.approx(0.02)  # what the run's recent main-model calls cost


def test_measured_turn_prices_a_call_at_what_the_run_pays(session, store):
    """The formula (a cache read of the context plus 300 output tokens) has no cache writes in
    it; live turns cost about three times as much (F36)."""
    for cost in (0.04, 0.05):
        store.log_request(session.run_id, role="main", model="claude-sonnet-4-6", status=200, input_tokens=3,
                          cache_write_5m=0, cache_write_1h=2500, cache_read=40000, output_tokens=400, cost_usd=cost)
    pr = Prices.for_session(session)
    assert pr.turn_usd == pytest.approx((0.02 + 0.04 + 0.05) / 3, abs=1e-6)
    formula, measured = Planner(), Planner(measured_turn=True)
    assert formula.one_more_turn(pr) == pytest.approx(pr.context * pr.p_read + 300 * pr.p_out)
    assert measured.one_more_turn(pr) == pr.turn_usd > formula.one_more_turn(pr)
    assert measured.one_more_turn(Prices(3e-6, 1.5e-5, 3e-7, 2.0, 30_000)) == formula.one_more_turn(
        Prices(3e-6, 1.5e-5, 3e-7, 2.0, 30_000))  # nothing measured yet: the formula


def test_decide_applies_cheapest_and_falls_through_when_a_module_declines(session):
    res = res_for("Read", {"file_path": "/w/handbook/tariff.md"}, "read", words(15000))
    m3, m4, m1b = Stub("m3_delegate", declines=True), Stub("m4_offload"), Stub("m1b_pd_out", eligible=False)
    out = Planner().decide(res, session, [m3, m4, m1b])
    assert m3.calls == 1 and m1b.calls == 0  # ineligible modules are never priced or applied
    ev = session.store.events(session.run_id, "plan")[-1]["data"]
    names = [o["module"] for o in ev["options"]]
    assert "m1b_pd_out" not in names and ev["content_class"] == "doc"
    # M4 on prose is priced above leaving it (F18), so the fall-through stops at "leave"
    assert out is None and ev["chosen"] == "leave"


def test_runtime_arbitrates_instead_of_chaining(make_session, store):
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}, "m1b_pd_out": {}})
    s.config.planner = {"enabled": True}
    rt = Runtime.build(s, ALL, layer="tool")
    assert rt.planner is not None
    text = "\n".join(f"INFO svc=api req={i} status=200 route=/v2/items" for i in range(4000))
    out = rt.on_tool_result(res_for("Bash", {"command": "cat logs/api.log"}, "shell", text))
    plans = s.store.events(s.run_id, "plan")
    transforms = s.store.events(s.run_id, "transform")
    assert len(plans) == 1 and len(transforms) == 1  # exactly one module rewrote the output
    assert transforms[0]["module"] == plans[0]["data"]["chosen"] and out is not None
    assert Runtime.build(make_session(modules={"m4_offload": {}}, run_id="r2"), ALL).planner is None


def test_calibrate_measures_ratio_expansion_and_native_readback(make_session, store, tmp_path):
    s = make_session(run_id="cal")
    store.register_run("cal", config={}, meta={})
    doc = words(4000)
    ref = "ref_doc1"
    store.put_artifact(ref, "cal", "m4_offload", "read:/w/guide.md", doc)
    store.log_event("cal", "tool_result", "", call_id="t1", tool="Read", tool_kind="read", tokens=4000)
    store.log_event("cal", "transform", "m4_offload", call_id="t1", tokens_before=4000,
                    tokens_after=1000, ref=ref)
    store.log_event("cal", "expand", "m4_offload", ref=ref, tokens=1500)
    store.log_event("cal", "expand", "m4_offload", ref=ref, tokens=500)
    store.log_event("cal", "tool_result", "", call_id="t2", tool="Bash", tool_kind="shell",
                    tokens=20000, native_persisted=True)
    store.log_event("cal", "native_expand", "native_persist", call_id="t3", tool="Read")
    store.log_event("cal", "tool_result", "", call_id="t3", tool="Read", tool_kind="read", tokens=6000)
    p = calibrate([store.path])
    assert p.options["m4_offload"]["doc"] == Prior(ratio=0.25, p_expand=1.0, expand_tokens=2000.0,
                                                   expand_calls=2.0, n=1, expand_ratio=0.5)
    assert p.native["shell"].p_expand == 1.0 and p.native["shell"].expand_tokens == 6000
    p.save(tmp_path / "p.json")
    assert Priors.load(tmp_path / "p.json").options["m4_offload"]["doc"].ratio == 0.25
    assert s.run_id == "cal"


# -- v2 options ---------------------------------------------------------------------------------
DOC_PRIORS = Priors(
    options={"m3_delegate": {"doc": Prior(ratio=0.05, p_expand=0.1, expand_tokens=3000, expand_calls=1, n=20),
                             "readback": Prior(ratio=0.05, p_expand=0.9, expand_tokens=15000,
                                               expand_calls=2, n=20)},
             "m4_offload": {"log": Prior(ratio=0.2, p_expand=0.0, expand_tokens=0, expand_calls=0, n=15),
                            "*": Prior(ratio=0.2, p_expand=0.0, expand_tokens=0, expand_calls=0, n=15)}},
    worker_usd_per_token=0.5e-6, worker_seconds=20, remaining_calls=3.4)


def test_v1_defaults_ignore_v2_signals(session):
    p = Planner(DOC_PRIORS)
    assert (p.readback, p.tie_margin, p.pessimism) == (False, 0.0, 0.0)
    res = res_for("Read", {"file_path": "/w/tool-results/b1.txt"}, "read", words(15000),
                  {"native_readback": True})
    assert p.options(res, session, [Stub("m3_delegate")])[0] == "doc"


def test_readback_is_priced_as_its_own_class(session):
    res = res_for("Read", {"file_path": "/w/tool-results/b1.txt"}, "read", words(15000),
                  {"native_readback": True})
    v1 = Planner(DOC_PRIORS).options(res, session, [Stub("m3_delegate")])[1]
    cls, v2 = Planner(DOC_PRIORS, readback=True).options(res, session, [Stub("m3_delegate")])
    assert v1[0].module == "m3_delegate"  # as a doc, a worker summary looks cheap
    assert cls == "readback" and v2[0].module == ""  # the agent asked for all of it: leave it


def test_tie_margin_keeps_near_ties_unchanged(session):
    res = res_for("Read", {"file_path": "/w/handbook/tariff.md"}, "read", words(15000))
    planner = Planner(DOC_PRIORS)
    opts = planner.options(res, session, [Stub("m3_delegate")])[1]
    leave = next(o for o in opts if not o.module)
    gain = 1 - opts[0].cost / leave.cost
    assert opts[0].module == "m3_delegate" and 0 < gain < 1
    m3 = Stub("m3_delegate")
    assert Planner(DOC_PRIORS, tie_margin=gain + 0.01).decide(res, session, [m3]) is None
    assert m3.calls == 0 and session.store.events(session.run_id, "plan")[-1]["data"]["chosen"] == "leave"
    assert Planner(DOC_PRIORS, tie_margin=gain - 0.01).decide(res, session, [m3]) is not None


def test_idle_planner_prices_and_logs_but_never_applies(session, make_session, store):
    """The control cell (C11_planner_idle): the decision is made and logged with what it would
    have done, and the output is left alone."""
    res = res_for("Read", {"file_path": "/w/handbook/tariff.md"}, "read", words(15000))
    m3 = Stub("m3_delegate")
    assert Planner(DOC_PRIORS).decide(res, session, [m3]) is not None and m3.calls == 1
    idle = Stub("m3_delegate")
    assert Planner(DOC_PRIORS, idle=True).decide(res, session, [idle]) is None and idle.calls == 0
    ev = session.store.events(session.run_id, "plan")[-1]["data"]
    assert ev["chosen"] == "leave" and ev["idle"] is True and ev["would"] == "m3_delegate"
    assert len(ev["options"]) == 2  # priced as the live Planner prices it
    from prism.bench.conditions import CONDITIONS, PLANNER, baseline_of, config_for

    assert CONDITIONS["C11_planner_idle"] == CONDITIONS["C11_planner_v5"]
    assert PLANNER["C11_planner_idle"] == {**PLANNER["C11_planner_v5"], "idle": True}
    assert baseline_of("C11_planner_idle") == "C0_recheck7"
    # a batch without the mapped baseline pairs with its own recheck (C11 on the SWE-bench slice)
    assert baseline_of("C11_planner_v5") == "C0_recheck5"
    assert baseline_of("C11_planner_v5", {"C0_recheck7", "C11_planner_v5", "C11_planner_idle"}) == "C0_recheck7"
    assert baseline_of("C11_planner_v5", {"C0_recheck5", "C0_recheck7"}) == "C0_recheck5"
    assert baseline_of("C11_planner_v5", {"C0_baseline", "C11_planner_v5"}) == "C0_baseline"
    # replay and the report read the idle control's would-be choice
    from prism.planner.replay import Decision

    d = Decision("r", "t", {"chosen": "leave", "idle": True, "would": "m3_delegate"}, None, False)
    assert d.chosen == "m3_delegate"
    assert Decision("r", "t", {"chosen": "leave", "would": "m3_delegate"}, None, False).chosen == "leave"
    s = make_session(modules=config_for("C11_planner_idle")["modules"], run_id="idle")
    s.config.planner = config_for("C11_planner_idle")["planner"]
    assert Runtime.build(s, ALL, layer="tool").planner.idle is True


def test_upper_bound():
    assert upper_bound(0.5, 0, 1.0) == 1.0  # never measured: assume the worst
    assert upper_bound(0.3, 20, 0.0) == pytest.approx(0.3)
    assert 0.05 < upper_bound(0.0, 15, 1.0) < 0.07
    assert upper_bound(0.5, 10, 1.0) > upper_bound(0.5, 100, 1.0) > 0.5


def test_pessimism_leaves_unmeasured_classes_alone(session):
    doc = res_for("Read", {"file_path": "/w/handbook/tariff.md"}, "read", words(15000))
    log = res_for("Bash", {"command": "cat logs/api.log"}, "shell", words(3000))
    m4 = [Stub("m4_offload")]
    # v1 borrows M4's average over other classes for docs; it has never been measured on one
    assert Planner(DOC_PRIORS).options(doc, session, m4)[1][0].module == "m4_offload"
    pessimist = Planner(DOC_PRIORS, pessimism=1.0)
    assert pessimist.options(doc, session, m4)[1][0].module == ""
    assert pessimist.options(log, session, m4)[1][0].module == "m4_offload"  # 0/15 expanded: still wins
    assert DOC_PRIORS.get("m4_offload", "doc", strict=True) == Prior(
        ratio=0.2, p_expand=1.0, expand_tokens=0.0, expand_calls=0.0, n=0)


def test_runtime_passes_v2_options(make_session, store):
    s = make_session(modules={"m4_offload": {}})
    s.config.planner = {"enabled": True, "readback": True, "tie_margin": 0.05, "pessimism": 1.0}
    p = Runtime.build(s, ALL, layer="tool").planner
    assert (p.readback, p.tie_margin, p.pessimism) == (True, 0.05, 1.0)


def test_priors_load_by_bare_name():
    assert Priors.load("priors_default.json").options  # shipped with the package
    assert Priors.load("no_such_priors.json").source == "defaults"


def test_replay_reproduces_logged_decisions(make_session, store):
    rid = "doc_qa.C7_planner.claude_code.r0.a"
    store.register_run(rid, config={}, meta={})
    s = make_session(run_id=rid)
    store.log_request(rid, role="main", model="claude-sonnet-4-6", status=200, input_tokens=3,
                      cache_write_5m=0, cache_write_1h=2000, cache_read=38000, output_tokens=200,
                      cost_usd=0.02)
    planner = Planner(DOC_PRIORS)
    for i, text in enumerate([words(15000), words(800)]):
        res = ToolResult(ToolCall("Read", {"file_path": f"/w/h{i}.md"}, f"c{i}", "read"), text, False)
        planner.decide(res, s, [Stub("m3_delegate")])  # the worker's fixed cost loses on 800 tokens
    decs = list(decisions(store.path, "C7_planner"))
    assert [d.chosen for d in decs] == ["m3_delegate", "leave"]
    assert len(decs) == 2 and decs[0].task == "doc_qa" and decs[0].prices == Prices.for_session(s)
    same = compare(decs, lambda _t: planner)["doc_qa"]
    assert (same.decisions, same.agree) == (2, 2)
    other = compare(decs, lambda _t: Planner(DOC_PRIORS, tie_margin=0.99))["doc_qa"]
    assert other.agree == 1 and [new for _, new in other.changed] == ["leave"]


# -- v3: leave priced for its own re-reads (F25) -------------------------------------------------
def _call(store, rid, cid, path, tokens, **result):
    store.log_event(rid, "tool_call", "", call_id=cid, tool="Read", tool_kind="read", target=path,
                    source=f"read:{path}")
    store.log_event(rid, "tool_result", "", call_id=cid, tool="Read", tool_kind="read", tokens=tokens,
                    **result)


def test_calibrate_measures_rereads_of_outputs_left_alone(store):
    rid = "doc_qa.C0_baseline.claude_code.r0.a"
    store.register_run(rid, config={}, meta={})
    _call(store, rid, "t1", "/w/guide.md", 4000)  # left alone, read again below (3000 tokens)
    _call(store, rid, "t2", "/w/other.md", 5000)  # left alone, never re-read
    _call(store, rid, "t3", "/w/guide.md", 3000)  # the re-read; itself never re-read
    _call(store, rid, "t4", "/w/tiny.md", 500)  # below the modules' thresholds: not a decision
    _call(store, rid, "t5", "/w/dump.txt", 9000, native_persisted=True)  # the native population
    _call(store, rid, "t6", "/w/code.py", 6000)
    store.log_event(rid, "transform", "m4_offload", call_id="t6", tokens_before=6000, tokens_after=600,
                    ref="r6")  # rewritten: a module's row, not leave's
    p = calibrate([store.path])
    assert p.leave["doc"] == Prior(ratio=1.0, p_expand=round(1 / 3, 4), expand_tokens=3000.0,
                                   expand_calls=1.0, n=3, expand_ratio=0.75)
    assert "code" not in p.leave and p.leave["*"].n == 3
    assert p.get_leave("doc").n == 3 and p.get_leave("log").n == 3  # borrows the average
    assert p.get_leave("log", strict=True) == Prior(ratio=1.0, p_expand=0.0, expand_tokens=0.0,
                                                    expand_calls=0.0, n=0)


LEAVE_PRIORS = Priors(
    options={"m3_delegate": {"doc": Prior(ratio=0.05, p_expand=0.5, expand_tokens=12000, expand_calls=1.3,
                                          n=30)}},
    leave={"doc": Prior(ratio=1.0, p_expand=0.5, expand_tokens=12000, expand_calls=1.3, n=60),
           "*": Prior(ratio=1.0, p_expand=0.5, expand_tokens=12000, expand_calls=1.3, n=60)},
    worker_usd_per_token=0.5e-6, worker_seconds=25, remaining_calls=3.4)


def test_leave_debt_charges_the_no_op_for_its_own_rereads(session):
    """A 7K-token document (sla_credit's size, F29): under v1/v2 the worker's fixed cost plus the
    whole p_expand loses to leaving it; once leave pays for the same re-reads, M3 wins."""
    res = res_for("Read", {"file_path": "/w/contract.md"}, "read", words(7000))
    m3 = [Stub("m3_delegate")]
    v2 = Planner(LEAVE_PRIORS, readback=True, pessimism=1.0, tie_margin=0.05)
    assert v2.options(res, session, m3)[1][0].module == ""
    v3 = Planner(LEAVE_PRIORS, readback=True, pessimism=1.0, tie_margin=0.05, leave_debt=True)
    opts = v3.options(res, session, m3)[1]
    leave = next(o for o in opts if not o.module)
    assert opts[0].module == "m3_delegate" and leave.debt_usd > 0
    # pessimism doubts the action, not the no-op: leave's debt is its mean
    assert leave.debt_usd == pytest.approx(v3.debt(0.5, 12000, 1.3, Prices.for_session(session)))
    # an unmeasured class is not charged under pessimism, and borrows the average without it
    log = res_for("Bash", {"command": "cat logs/api.log"}, "shell", words(7000))
    assert v3.leave_prior_debt(v3.classify(log), 7000, Prices.for_session(session)) == 0.0
    lenient = Planner(LEAVE_PRIORS, leave_debt=True)
    assert lenient.leave_prior_debt("log", 7000, Prices.for_session(session)) == leave.debt_usd
    v3.decide(res, session, m3)
    assert session.store.events(session.run_id, "plan")[-1]["data"]["leave_debt"] is True


def test_runtime_passes_v3_option(make_session, store):
    s = make_session(modules={"m4_offload": {}})
    s.config.planner = {"enabled": True, "leave_debt": True, "failure_usd": 0.3, "relative_expand": True,
                        "measured_turn": True}
    p = Runtime.build(s, ALL, layer="tool").planner
    assert p.leave_debt is True and p.failure_usd == 0.3 and p.relative_expand is True
    assert p.measured_turn is True


def test_relative_expansion_scales_recovery_with_the_output(session):
    """One class pools a 25K diff with 3K ones (F36): the absolute mean under-prices recovering the
    big one and over-prices the small ones; the measured share of the output does neither."""
    priors = Priors(options={"m1b_pd_out": {"diff": Prior(ratio=0.05, p_expand=1.0, expand_tokens=8000,
                                                          expand_calls=3, n=20, expand_ratio=0.7)}},
                    leave={"diff": Prior(ratio=1.0, p_expand=0.0, expand_tokens=0, expand_calls=0, n=10)},
                    remaining_calls=3.4)
    pr = Prices.for_session(session)
    flat, rel = Planner(priors), Planner(priors, relative_expand=True)
    big = priors.get("m1b_pd_out", "diff")
    assert rel.prior_debt(big, 25_000, pr) == pytest.approx(flat.debt(1.0, 17_500, 3, pr))
    assert rel.prior_debt(big, 3_000, pr) == pytest.approx(flat.debt(1.0, 2_100, 3, pr))
    assert flat.prior_debt(big, 25_000, pr) == flat.prior_debt(big, 3_000, pr)  # size-blind
    # the leave side scales the same way; a never-observed expansion still reads it all back
    lv = Priors(leave={"doc": Prior(ratio=1.0, p_expand=0.4, expand_tokens=9000, expand_calls=1.6, n=100,
                                    expand_ratio=0.5)})
    p = Planner(lv, leave_debt=True, relative_expand=True)
    assert p.leave_prior_debt("doc", 6_000, pr) == pytest.approx(p.debt(0.4, 3_000, 1.6, pr))
    unseen = Planner(priors, relative_expand=True, pessimism=1.0)
    assert unseen.prior_debt(Prior(p_expand=0.0, expand_tokens=0, expand_calls=0, n=5), 4_000, pr) > 0


# -- correctness priced (F30) ---------------------------------------------------------------------
def test_calibrate_measures_failure_rates_per_run(store):
    """A wrong answer is a run's outcome, attributed to every (module, class) that acted in it."""
    import json

    runs = {"sla_credit.C4_offload.claude_code.r0.a": False, "sla_credit.C4_offload.claude_code.r1.b": True,
            "sla_credit.C0_baseline.claude_code.r0.c": True, "doc_qa.C0_baseline.claude_code.r0.d": None}
    for rid in runs:
        store.register_run(rid, config={}, meta={})
        store.log_request(rid, role="main", model="claude-sonnet-4-6", status=200, input_tokens=1,
                          cache_write_5m=0, cache_write_1h=0, cache_read=0, output_tokens=1, cost_usd=0.2)
        _call(store, rid, "t1", "/w/contract.md", 6000)
        if "C4_offload" in rid:
            store.put_artifact(f"ref_{rid[-1]}", rid, "m4_offload", "read:/w/contract.md", words(6000))
            store.log_event(rid, "transform", "m4_offload", call_id="t1", tokens_before=6000,
                            tokens_after=2000, ref=f"ref_{rid[-1]}")
    lines = [json.dumps({"run_id": rid, "success": ok, "aborted": None}) for rid, ok in runs.items() if ok is not None]
    lines.append(json.dumps({"run_id": "x.C0.h.r0.e", "aborted": "stalled", "success": True}))  # no outcome
    from pathlib import Path

    (Path(store.path).parent / "results.jsonl").write_text("\n".join(lines), encoding="utf-8")
    p = calibrate([store.path])
    m4 = p.options["m4_offload"]["doc"]
    assert (m4.p_fail, m4.n_fail) == (0.5, 2) and p.options["m4_offload"]["*"].n_fail == 2
    assert (p.leave["doc"].p_fail, p.leave["doc"].n_fail) == (0.0, 1)  # the doc_qa run has no outcome
    assert p.run_usd == pytest.approx(0.2)
    assert p.get("m4_offload", "log", strict=True).p_fail == 0.5  # unmeasured: the module's average


# -- v5: outcome priors (F37) ---------------------------------------------------------------------
def test_calibrate_measures_end_to_end_effects_per_module_and_class(store):
    """A run's paired cost change, attributed to the (module, class) pairs it rewrote by token
    share, per million tokens rewritten; Planner runs pair with their same-time baseline."""
    import json
    from pathlib import Path

    from prism.planner.priors import Outcome

    runs = {  # run id: (cost, [(module, class, tokens)])
        "doc_qa.C3_delegate.claude_code.r0.a": (0.10, [("m3_delegate", "doc", 10_000)]),
        "doc_qa.C3_delegate.claude_code.r1.b": (0.14, [("m3_delegate", "doc", 10_000)]),
        "doc_qa.C0_baseline.claude_code.r0.c": (0.20, []),
        "doc_qa.C0_baseline.claude_code.r1.d": (0.22, []),
        "doc_qa.C1_pdout.claude_code.r0.e": (0.24, [("m1b_pd_out", "doc", 6_000), ("m1b_pd_out", "code", 2_000)]),
        "doc_qa.C1_pdout.claude_code.r3.f": (0.30, [("m1b_pd_out", "doc", 6_000)]),  # no baseline rep 3
        "doc_qa.C9_planner_v3.claude_code.r0.g": (0.12, [("m3_delegate", "doc", 10_000)]),
        "doc_qa.C0_recheck3.claude_code.r0.h": (0.20, []),
    }
    lines = []
    for rid, (cost, acts) in runs.items():
        store.register_run(rid, config={}, meta={})
        task, cond, _h, rep, _x = rid.split(".")
        lines.append(json.dumps({"run_id": rid, "task": task, "condition": cond, "rep": int(rep[1:]),
                                 "aborted": None, "success": True, "metrics": {"cost_usd": cost}}))
        for i, (mod, cls, tok) in enumerate(acts):
            src = f"read:/w/{cls}{i}.{'md' if cls == 'doc' else 'py'}"
            store.put_artifact(f"ref_{rid[-1]}{i}", rid, mod, src, words(tok))
            store.log_event(rid, "transform", mod, call_id=f"t{i}", tokens_before=tok, tokens_after=500,
                            ref=f"ref_{rid[-1]}{i}", **({"content_class": cls} if mod == "m3_delegate" else {}))
    (Path(store.path).parent / "results.jsonl").write_text("\n".join(lines), encoding="utf-8")
    p = calibrate([store.path])
    m3 = p.get_outcome("m3_delegate", "doc")
    # three runs: -0.10, -0.08 and -0.08 (C9 vs. C0_recheck3) over 10K tokens each -> -$8.67/MTok
    assert m3.runs == 3 and m3.tokens == 30_000 and m3.usd_per_mtok == pytest.approx(-8.67, abs=0.01)
    assert m3.se_per_mtok > 0
    # C1 r0: +0.04 over 8K rewritten, split 6K doc / 2K code -> +$5/MTok on each; r3 has no pair
    assert p.get_outcome("m1b_pd_out", "doc") == Outcome(usd_per_mtok=5.0, se_per_mtok=0.0, runs=1, tokens=6_000)
    assert p.get_outcome("m1b_pd_out", "code").runs == 1 and p.get_outcome("m4_offload", "doc") is None
    p.save(Path(store.path).parent / "p.json")
    assert Priors.load(Path(store.path).parent / "p.json").get_outcome("m3_delegate", "doc") == m3


OUTCOME_PRIORS = Priors(
    options={"m3_delegate": {"doc": Prior(ratio=0.05, p_expand=0.9, expand_tokens=0, expand_calls=1.5, n=10,
                                          expand_ratio=1.0)},  # the accounting: too risky to delegate
             "m1b_pd_out": {"doc": Prior(ratio=0.4, p_expand=0.0, expand_tokens=0, expand_calls=0, n=10)}},
    outcomes={"m3_delegate": {"doc": Outcome(usd_per_mtok=-8.0, se_per_mtok=2.0, runs=6, tokens=60_000)},
              "m1b_pd_out": {"doc": Outcome(usd_per_mtok=3.0, se_per_mtok=1.0, runs=2, tokens=12_000)}},
    worker_usd_per_token=0.5e-6, worker_seconds=25, remaining_calls=3.4)


def test_outcome_priors_price_a_measured_effect_over_the_accounting(session):
    res = res_for("Read", {"file_path": "/w/contract.md"}, "read", words(7000))
    mods = [Stub("m3_delegate"), Stub("m1b_pd_out")]
    pr = Prices.for_session(session)
    accounted = {o.module or "leave": o for o in Planner(OUTCOME_PRIORS, pessimism=1.0).options(res, session, mods)[1]}
    assert accounted["m3_delegate"].cost > accounted["leave"].cost  # the accounting says leave
    v5 = Planner(OUTCOME_PRIORS, pessimism=1.0, outcome_priors=True)
    opts = {o.module or "leave": o for o in v5.options(res, session, mods)[1]}
    n = opts["leave"].tokens
    # measured: leave plus (-8 + 1 x 2) $/MTok x 7K tokens, the pessimistic bound
    assert opts["m3_delegate"].measured_usd == pytest.approx(opts["leave"].cost + (-8 + 2) * n / 1e6)
    assert opts["m3_delegate"].cost == opts["m3_delegate"].measured_usd < opts["leave"].cost
    assert opts["m1b_pd_out"].measured_usd is None  # 2 runs: below min_outcome_runs, the accounting
    assert v5.choice(list(opts.values())) == "m3_delegate"
    assert Planner(OUTCOME_PRIORS, outcome_priors=True).measured("m3_delegate", "doc", 7000, 0.1) == pytest.approx(
        0.1 - 8 * 7000 / 1e6)  # no pessimism: the mean
    assert v5.measured("m3_delegate", "log", 7000, 0.1) is None  # never borrowed across classes
    v5.decide(res, session, mods)
    ev = session.store.events(session.run_id, "plan")[-1]["data"]
    assert ev["outcome_priors"] is True and "measured" in next(o for o in ev["options"] if o["module"] == "m3_delegate")
    assert pr.turn_usd > 0


def test_runtime_passes_v5_option(make_session, store):
    s = make_session(modules={"m4_offload": {}})
    s.config.planner = {"enabled": True, "outcome_priors": True, "min_outcome_runs": 2}
    p = Runtime.build(s, ALL, layer="tool").planner
    assert p.outcome_priors is True and p.min_outcome_runs == 2


FAIL_PRIORS = Priors(
    options={"m1b_pd_out": {"doc": Prior(ratio=0.4, p_expand=0.0, expand_tokens=0, expand_calls=0, n=10,
                                         p_fail=0.1, n_fail=10)},
             "m3_delegate": {"doc": Prior(ratio=0.05, p_expand=0.0, expand_tokens=0, expand_calls=0, n=10,
                                          p_fail=0.0, n_fail=10)}},
    leave={"doc": Prior(ratio=1.0, p_expand=0.0, expand_tokens=0, expand_calls=0, n=20, p_fail=0.05, n_fail=20)},
    worker_usd_per_token=0.5e-6, worker_seconds=25, remaining_calls=3.4, run_usd=0.3)


def test_failure_usd_prices_the_chance_of_a_wrong_answer(session):
    res = res_for("Read", {"file_path": "/w/contract.md"}, "read", words(7000))
    mods = [Stub("m1b_pd_out"), Stub("m3_delegate")]
    off = Planner(FAIL_PRIORS).options(res, session, mods)[1]
    assert all(o.fail_usd == 0.0 for o in off)
    on = Planner(FAIL_PRIORS, failure_usd=0.3)
    opts = {o.module or "leave": o for o in on.options(res, session, mods)[1]}
    assert opts["m1b_pd_out"].fail_usd == pytest.approx(0.03)  # 10% of a $0.30 run
    assert opts["m3_delegate"].fail_usd == 0.0 and opts["leave"].fail_usd == pytest.approx(0.015)
    assert opts["m1b_pd_out"].cost == opts["m1b_pd_out"].keep_usd + 0.03
    # measured means even under pessimism: an upper bound on 0 of 10 would price M3 out of
    # every small output (see Planner.fail)
    pess = Planner(FAIL_PRIORS, failure_usd=0.3, pessimism=1.0)
    same = {o.module or "leave": o for o in pess.options(res, session, mods)[1]}
    assert [same[k].fail_usd for k in opts] == [opts[k].fail_usd for k in opts]
    on.decide(res, session, mods)
    ev = session.store.events(session.run_id, "plan")[-1]["data"]
    assert ev["failure_usd"] == 0.3 and all("fail" in o for o in ev["options"])


def test_calibrate_counts_readbacks_apart_and_excludes_runs(make_session, store):
    for rid in ("doc_qa.C3.claude_code.r0.a", "diff_review.C3.claude_code.r0.b"):
        store.register_run(rid, config={}, meta={})
        store.put_artifact(f"ref_{rid[:4]}", rid, "m3_delegate", "read:/w/x.txt", words(4000))
        store.log_event(rid, "tool_result", "", call_id="t1", tool="Read", tool_kind="read", tokens=4000)
        store.log_event(rid, "transform", "m3_delegate", call_id="t1", tokens_before=4000,
                        tokens_after=200, ref=f"ref_{rid[:4]}", content_class="doc")
    store.log_event("diff_review.C3.claude_code.r0.b", "native_expand", "native_persist", call_id="t1")
    both = calibrate([store.path])
    assert both.options["m3_delegate"]["doc"].n == 1 and both.options["m3_delegate"]["readback"].n == 1
    held_out = calibrate([store.path], exclude=lambda rid: rid.startswith("diff_review."))
    assert "readback" not in held_out.options["m3_delegate"]
