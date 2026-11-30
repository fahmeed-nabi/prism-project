"""The side-by-side demo: what the page shows at time t, replay selection, the HTTP surface."""

import json
import time
import urllib.request

import pytest

from prism.adapters.claude_code.hook import handle
from prism.demo.feed import snapshot
from prism.demo.server import Demo, make_server


def _run(store, run_id, t0):
    store.register_run(run_id, config={}, meta={})
    store._conn().execute("UPDATE runs SET created=? WHERE run_id=?", (t0, run_id))


def _req(store, run_id, ts, role="main", cost=0.01, ctx=30_000):
    store.log_request(run_id, role=role, model="claude-haiku-5-5" if role == "worker" else "claude-sonnet-4-6",
                      status=200, input_tokens=3, cache_write_5m=0, cache_write_1h=0, cache_read=ctx,
                      output_tokens=100, cost_usd=cost)
    store._conn().execute("UPDATE requests SET ts=? WHERE id=(SELECT MAX(id) FROM requests)", (ts,))


def _ev(store, run_id, ts, kind, module="", **data):
    store.log_event(run_id, kind, module, **data)
    store._conn().execute("UPDATE events SET ts=? WHERE id=(SELECT MAX(id) FROM events)", (ts,))


@pytest.fixture
def recorded(store):
    """A Prism run: a read, the Planner delegates it (worker takes 30 s), the agent finishes."""
    t0 = 1000.0
    rid = "doc_qa.C7_planner.claude_code.r0.aaaaaa"
    _run(store, rid, t0)
    _req(store, rid, t0 + 5)
    _ev(store, rid, t0 + 6, "tool_call", tool="Read", call_id="c1", target="/w/handbook.md")
    _ev(store, rid, t0 + 8, "tool_result", tool="Read", call_id="c1", tokens=23_000)
    _ev(store, rid, t0 + 8.1, "plan_apply", "m3_delegate", call_id="c1", cost_usd=0.09)
    _req(store, rid, t0 + 38, role="worker", cost=0.012)
    _ev(store, rid, t0 + 38.1, "transform", "m3_delegate", call_id="c1", tokens_before=23_000,
        tokens_after=900)
    _ev(store, rid, t0 + 38.2, "plan", "m3_delegate", call_id="c1", tool="Read", chosen="m3_delegate",
        tokens=23_000, content_class="doc",
        options=[{"module": "leave", "cost_usd": 0.16}, {"module": "m3_delegate", "cost_usd": 0.09}])
    _req(store, rid, t0 + 45, cost=0.02, ctx=12_000)
    _ev(store, rid, t0 + 50, "run_end", success=True, detail="ok", cost_usd=0.042)
    return rid


def test_snapshot_reveals_only_what_happened_by_t(store, recorded):
    early = snapshot(store, recorded, 20)
    assert early["calls"] == 1 and early["cost"] == pytest.approx(0.01) and early["end"] is None
    kinds = [i["type"] for i in early["items"]]
    assert kinds == ["tool", "pending"]  # decided, the worker is still reading
    assert early["items"][0]["target"] == "/w/handbook.md" and early["items"][0]["tokens"] == 23_000

    done = snapshot(store, recorded, None)
    assert [i["type"] for i in done["items"]] == ["tool", "plan", "transform"]
    plan, transform = done["items"][1], done["items"][2]
    assert plan["t"] < transform["t"] and plan["options"][0]["module"] == "m3_delegate"
    assert transform["worker"]["cost"] == pytest.approx(0.012)  # the worker's cost on the rewrite
    assert done["context"] == 30_003 and done["end"]["success"]  # peak, not last
    assert done["cost"] == pytest.approx(0.042)


def test_targets_are_shortened_for_the_audience():
    from prism.demo.feed import short_target, short_tool

    work = r"C:\out\runs\r1\work"
    assert short_target(r"C:\out\runs\r1\work\pricing\quota.py", work) == r"pricing\quota.py"
    assert short_target(r"C:\Users\u\.claude\projects\p\s\tool-results\b1.txt", work) == "saved output b1.txt"
    assert short_target("git diff HEAD~1 HEAD", work) == "git diff HEAD~1 HEAD"
    assert short_tool("mcp__prism__prism_expand") == "prism_expand" and short_tool("Read") == "Read"


def test_runs_recorded_before_run_end_finish_at_their_wall_time(store):
    rid = "doc_qa.C0_recheck.claude_code.r0.bbbbbb"
    _run(store, rid, 2000.0)
    _req(store, rid, 2010.0)
    record = {"wall_s": 30.0, "success": True, "check_detail": "ok", "metrics": {"cost_usd": 0.01}}
    assert snapshot(store, rid, 20, record)["end"] is None
    assert snapshot(store, rid, 40, record)["end"]["success"]


def _results(tmp_path, rows):
    (tmp_path / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def test_replay_picks_the_typical_rep(tmp_path, store):
    rows = []
    # Prism costs 0.20, 0.25, 0.30, 0.40, 0.90 across reps: the median run is r1, not the cheapest
    for rep, (base, prism) in enumerate([(0.5, 0.20), (0.5, 0.30), (0.5, 0.25), (0.5, 0.90), (0.5, 0.40)]):
        for cond, cost in (("C0_recheck", base), ("C7_planner", prism)):
            rows.append({"run_id": f"diff_review.{cond}.claude_code.r{rep}.x", "task": "diff_review",
                         "condition": cond, "rep": rep, "aborted": None, "metrics": {"cost_usd": cost}})
    _results(tmp_path, rows)
    demo = Demo.replay(tmp_path, "diff_review", ["C0_recheck", "C7_planner"])
    assert demo.run_ids == ["diff_review.C0_recheck.claude_code.r1.x", "diff_review.C7_planner.claude_code.r1.x"]
    assert Demo.replay(tmp_path, "diff_review", ["C0_recheck", "C7_planner"], rep=0).run_ids[1].endswith("r0.x")
    with pytest.raises(ValueError):
        Demo.replay(tmp_path, "diff_review", ["C0_recheck", "C6_stack"], rep=0)


def test_server_starts_and_resets_a_replay(tmp_path, store, recorded):
    _results(tmp_path, [{"run_id": recorded, "task": "doc_qa", "condition": "C7_planner", "rep": 0,
                         "aborted": None, "wall_s": 50, "success": True, "metrics": {"cost_usd": 0.042}}])
    demo = Demo("doc_qa", ["C7_planner"], store, "replay", [recorded], speed=1000.0)
    server = make_server(demo, port=0)
    import threading

    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        def get(path):
            return json.loads(urllib.request.urlopen(url + path, timeout=5).read())

        assert not get("/state")["started"]
        assert b"Prism" in urllib.request.urlopen(url + "/", timeout=5).read()
        urllib.request.urlopen(urllib.request.Request(url + "/start", method="POST"), timeout=5)
        time.sleep(0.2)
        st = get("/state")
        assert st["started"] and st["lanes"][0]["label"] == "Claude Code + Prism"
        assert st["lanes"][0]["end"]["success"]  # 1000x: the whole run has played
        urllib.request.urlopen(urllib.request.Request(url + "/reset", method="POST"), timeout=5)
        assert not get("/state")["started"]
    finally:
        server.shutdown()


def test_export_frames_match_the_snapshot_at_every_moment(store, recorded):
    from prism.demo.export import export_html, frames

    demo = Demo("doc_qa", ["C7_planner"], store, "replay", [recorded])
    fr = frames(demo, recorded)
    assert [t for t, _ in fr] == sorted(t for t, _ in fr) and fr[0][0] < 1
    for at in (0, 7, 20, 38.15, 49, 60):  # the page shows the last frame at or before its clock
        shown = [s for t, s in fr if t <= at][-1] if at >= fr[0][0] else fr[0][1]
        assert shown == snapshot(store, recorded, at), at
    html = export_html(demo)
    assert "window.PRISM_STATIC = " in html and html.count("<script>") == 2 and "</script>" in html


def test_overview_summarizes_every_task_and_harness(tmp_path):
    from prism.demo.overview import overview

    rows = []
    for rep in range(3):
        for cond, cost in (("C0_baseline", 1.0), ("C3_delegate", 0.5), ("C4_offload", 1.2),
                           ("C6_stack", 0.9), ("C7_planner", 0.7 + rep * 0.01)):
            rows.append({"run_id": f"doc_qa.{cond}.h.r{rep}", "task": "doc_qa", "harness": "claude_code",
                         "condition": cond, "rep": rep, "success": True, "wall_s": 1,
                         "harness_reported_cost_usd": None, "aborted": None,
                         "metrics": {"cost_usd": cost, "cache_hit_rate": 0.9, "api_calls": 5, "subagents": 0,
                                     "peak_context_tokens": 1, "local_tokens_saved": 0, "transforms": {},
                                     "recovery_debt_tokens": 0, "expands": 0}})
    _results(tmp_path, rows)
    o = overview(tmp_path)
    doc = next(t for t in o["benchmark"]["tasks"] if t["task"] == "doc_qa")
    assert doc["best"]["label"] == "M3 delegate" and doc["best"]["pct"] == -50.0
    assert doc["planner"]["pct"] == pytest.approx(-29.0) and doc["stack"]["pct"] == pytest.approx(-10.0)
    assert o["benchmark"]["runs"] == 15 and o["benchmark"]["grouped"] and doc["in_sample"]
    mods = {m["name"]: m["support"] for m in o["harness"]["modules"]}
    assert mods["m2_masking"]["proxy_only"] and not mods["m3_delegate"]["proxy_only"]
    assert any(n["harness"] == "Pi" for n in o["harness"]["native"])
    assert "benchmark" not in overview(tmp_path / "missing")
    # a later Planner version from its own batch, paired with its own same-time baseline; the
    # stack and single modules still come from the matrix
    later = tmp_path / "v3"
    later.mkdir()
    _results(later, [{**r, "run_id": f"doc_qa.{c}.h.r{r['rep']}", "condition": c,
                      "metrics": {**r["metrics"], "cost_usd": cost}}
                     for r in rows if r["condition"] == "C0_baseline"
                     for c, cost in (("C0_recheck3", 0.8), ("C9_planner_v3", 0.4))])
    o3 = overview([tmp_path, later], planner="C9_planner_v3")["benchmark"]
    doc3 = next(t for t in o3["tasks"] if t["task"] == "doc_qa")
    assert doc3["planner"]["pct"] == pytest.approx(-50.0) and doc3["planner"]["label"] == "Prism Planner v3"
    assert doc3["best"]["pct"] == -50.0 and doc3["stack"]["pct"] == pytest.approx(-10.0)
    assert o3["runs"] == 21 and not o3["grouped"] and all(t["in_sample"] for t in o3["tasks"])


def _row(task, cond, rep, cost, success=True):
    return {"run_id": f"{task}.{cond}.claude_code.r{rep}.x", "task": task, "harness": "claude_code",
            "condition": cond, "rep": rep, "success": success, "wall_s": 1, "aborted": None,
            "harness_reported_cost_usd": None, "metrics": {"cost_usd": cost, "cache_hit_rate": 0.9, "api_calls": 5, "subagents": 0,
                        "peak_context_tokens": 1, "local_tokens_saved": 0, "transforms": {},
                        "recovery_debt_tokens": 0, "expands": 0}}


def test_real_view_pools_each_workload_against_its_own_baseline(tmp_path):
    from prism.core.store import Store
    from prism.demo.overview import overview, pooled, real

    synth, swe = tmp_path / "synth", tmp_path / "swe"
    for d in (synth, swe):
        d.mkdir()
    _results(synth, [_row("doc_qa", c, rep, cost) for rep in range(3)
                     for c, cost in (("C0_recheck5", 1.0), ("C11_planner_v5", 0.6))])
    _results(swe, [_row(t, c, rep, cost, success=c != "C0_recheck7" or rep > 0) for rep in range(3)
                   for t in ("swe_a__b-1", "swe_locate_a__b-1")
                   for c, cost in (("C0_recheck7", 1.0), ("C11_planner_v5", 1.1))])
    store = Store(swe / "prism.sqlite")  # two tool outputs on one fix run, one of them large
    for tokens in (200, 9000):
        store.log_event("swe_a__b-1.C11_planner_v5.claude_code.r0.x", "tool_result", "", tokens=tokens)

    r = {w["key"]: w for w in real([synth, swe], "C11_planner_v5")["rows"]}
    assert set(r) == {"synthetic", "fix", "locate"}  # no masking batch, no masking row
    assert r["synthetic"]["pct"] == pytest.approx(-40.0) and r["synthetic"]["significant"]
    assert r["synthetic"]["label"].startswith("1 synthetic task")
    assert r["fix"]["pct"] == pytest.approx(10.0) and r["fix"]["pairs"] == 3
    assert r["fix"]["success"] == [3, 2] and r["fix"]["large_pct"] == 50.0
    assert r["locate"]["large_pct"] is None  # no tool outputs recorded for it
    # a real-repository batch stays out of the synthetic benchmark view
    assert overview([synth, swe], "C11_planner_v5")["benchmark"]["runs"] == 6
    assert pooled([(1.0, 1.0)]) is None


def test_every_baseline_condition_is_the_unmodified_harness():
    from prism.demo.server import label

    assert label("C0_baseline") == label("C0_recheck7") == "Claude Code"
    assert label("C11_planner_v5") == "Claude Code + Prism"


def test_hook_logs_the_call_target(make_session):
    s = make_session()
    handle({"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_use_id": "t1", "cwd": ".",
            "session_id": "s", "transcript_path": "",
            "tool_input": {"file_path": "/w/handbook.md", "offset": 200, "limit": 50}}, s)
    ev = s.store.events(s.run_id, "tool_call")[0]["data"]
    assert ev["target"] == "/w/handbook.md [lines 200+50]" and ev["source"] == "read:/w/handbook.md"


@pytest.mark.e2e
def test_live_demo_on_the_mock_upstream(tmp_path):
    demo = Demo.live(tmp_path / "out", "log_triage", ["C0_baseline", "C7_planner"], mock=True)
    demo.start()
    for th in demo.threads:
        th.join(timeout=300)
    st = demo.state()
    assert not st["errors"] and all(lane["end"] and lane["end"]["success"] for lane in st["lanes"])
    assert [lane["label"] for lane in st["lanes"]] == ["Claude Code", "Claude Code + Prism"]
