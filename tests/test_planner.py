"""Planner v1 (plan §6): priced choice among output modules, calibrated from measured runs."""

import pytest

from prism.core.runtime import Runtime
from prism.core.types import Capability, ToolCall, ToolResult
from prism.planner.planner import Planner, Prices
from prism.planner.priors import Prior, Priors, calibrate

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


@pytest.mark.parametrize(("res", "winner"), [
    # long prose -> delegate (F18: doc_qa)
    (res_for("Read", {"file_path": "/w/handbook/tariff.md"}, "read", words(15000)), "m3_delegate"),
    # grep over logs -> offload (F18: log_triage)
    (res_for("Bash", {"command": "grep -n config logs/api.log"}, "shell", words(3000)), "m4_offload"),
    # a data-heavy source file -> PD-Out (F18: suite_fix)
    (res_for("Read", {"file_path": "/w/tests/test_intake.py"}, "read", words(9000)), "m1b_pd_out"),
    # a large output the harness already offloaded -> leave it (F20/F22: diff_review)
    (res_for("Bash", {"command": "git diff HEAD~1 HEAD"}, "shell", words(25000),
             {"native_visible_tokens": 575}), "leave"),
    # failing tests, natively offloaded under the wrapper -> PD-Out, not offload (F21: bug_fix)
    (res_for("Bash", {"command": "python -m unittest discover -s tests"}, "shell", words(10000),
             {"native_visible_tokens": 575}), "m1b_pd_out"),
])
def test_default_priors_pick_the_full_matrix_winner(session, res, winner):
    _, opts = Planner().options(res, session, [m for m in MODULES if m.eligible(res, session)])
    assert (opts[0].module or "leave") == winner, [o.as_dict() for o in opts]


def test_prices_follow_the_run(session, store):
    pr = Prices.for_session(session)
    assert pr.write_mult == 2.0 and pr.context == 40003  # 1-hour cache writes, last request size
    assert pr.p_in == pytest.approx(3e-6) and pr.p_read == pytest.approx(0.3e-6)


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
                                                   expand_calls=2.0, n=1)
    assert p.native["shell"].p_expand == 1.0 and p.native["shell"].expand_tokens == 6000
    p.save(tmp_path / "p.json")
    assert Priors.load(tmp_path / "p.json").options["m4_offload"]["doc"].ratio == 0.25
    assert s.run_id == "cal"
