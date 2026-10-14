import json
import shutil

import pytest

from prism.bench.conditions import CONDITIONS, config_for
from prism.bench.metrics import run_metrics
from prism.bench.report import bootstrap_ci, summarize
from prism.bench.tasks import TASKS
from prism.bench.tasks.base import ANSWER_FILE, state_digest
from prism.bench.tasks.bug_fix import BugFix
from prism.bench.tasks.repo_qa import CALLERS, TARGET, TARGET_FN


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_task_setup_is_deterministic(tmp_path, task_id):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    TASKS[task_id]().setup(a)
    TASKS[task_id]().setup(b)
    assert state_digest(a) == state_digest(b)


def test_log_triage_key_is_in_logs_not_on_error_line(tmp_path):
    t = TASKS["log_triage"]()
    t.setup(tmp_path)
    hits = [line for f in (tmp_path / "logs").iterdir()
            for line in f.read_text().splitlines() if t.key in line]
    assert len(hits) == 1 and " INFO " in hits[0] and "db.pool.max_size" in hits[0]
    (tmp_path / ANSWER_FILE).write_text(t.key)
    assert t.check(tmp_path, "").success
    (tmp_path / ANSWER_FILE).write_text(f"{t.key} or d-000000")
    assert not t.check(tmp_path, "").success



def test_log_triage_has_one_plausible_cause(tmp_path):
    """No other deploy lands near the onset (a live pilot run picked such a near-miss)."""
    import re as _re
    from datetime import datetime, timedelta

    t = TASKS["log_triage"]()
    t.setup(tmp_path)
    incident = datetime(2026, 10, 1, 14, 5)
    near = []
    for f in (tmp_path / "logs").iterdir():
        for line in f.read_text().splitlines():
            if "config reload" in line:
                ts = datetime.fromisoformat(line.split("Z ")[0])
                if incident - timedelta(minutes=30) <= ts <= incident + timedelta(minutes=5):
                    near.append(_re.search(r"d-[0-9a-f]{6}", line).group())
    assert near == [t.key]

def test_data_analysis_checker(tmp_path):
    t = TASKS["data_analysis"]()
    t.setup(tmp_path)
    assert t.key > 0
    (tmp_path / ANSWER_FILE).write_text(f"{t.key:,.2f}")
    assert t.check(tmp_path, "").success
    (tmp_path / ANSWER_FILE).write_text(f"{t.key + 1:.2f}")
    assert not t.check(tmp_path, "").success


def test_repo_qa_checker(tmp_path):
    t = TASKS["repo_qa"]()
    t.setup(tmp_path)
    assert (tmp_path / TARGET).exists()
    (tmp_path / ANSWER_FILE).write_text("\n".join([f"{TARGET}:{TARGET_FN}", *reversed(CALLERS)]))
    assert t.check(tmp_path, "").success
    (tmp_path / ANSWER_FILE).write_text("\n".join([f"{TARGET}:{TARGET_FN}", *CALLERS[:2]]))
    assert not t.check(tmp_path, "").success


def test_bug_fix_fails_then_passes_and_detects_test_edits(tmp_path):
    t = BugFix()
    t.setup(tmp_path)
    assert not t.check(tmp_path, "").success
    p = tmp_path / "ledger" / "periods.py"
    p.write_text(p.read_text().replace("month // 3 + 1", "(month - 1) // 3 + 1"))
    assert t.check(tmp_path, "").success
    (tmp_path / "tests" / "test_ledger.py").write_text("")
    assert not t.check(tmp_path, "").success


def test_conditions_are_valid_configs(make_session):
    from prism.core.config import PrismConfig
    from prism.core.runtime import Runtime
    from prism.core.types import Capability

    for name in CONDITIONS:
        s = make_session()
        s.config = PrismConfig.from_dict(config_for(name))
        Runtime.build(s, set(Capability))  # raises on unknown modules/params


def test_metrics_and_report(store):
    store.log_request("r", status=200, model="mock", input_tokens=100, cache_write_5m=50,
                      cache_write_1h=0, cache_read=850, output_tokens=10, cost_usd=0.01, latency_ms=5)
    store.log_event("r", "tool_result", "", call_id="c2", tokens=300)
    store.log_event("r", "transform", "m4_offload", tokens_before=1000, tokens_after=100)
    store.log_event("r", "expand", "m4_offload", tokens=200)
    store.log_event("r", "reread", "m4_offload", call_id="c2")
    m = run_metrics(store, "r")
    assert m["cache_hit_rate"] == 0.85 and m["local_tokens_saved"] == 900
    assert m["recovery_debt_tokens"] == 500 and m["debt_ratio"] == round(500 / 900, 4)
    recs = [{"task": "t", "harness": "h", "condition": c, "rep": 0, "success": True,
             "wall_s": 1, "harness_reported_cost_usd": None,
             "metrics": {**m, "cost_usd": cost}} for c, cost in (("C0_baseline", 1.0), ("C4", 0.8))]
    rows = {r["condition"]: r for r in summarize(recs)}
    assert rows["C4"]["delta_cost_pct"] == pytest.approx(-20.0)
    assert bootstrap_ci([1.0]) is None



def test_savings_vs_native_preview(store):
    """A rewrite of a natively persisted output is credited only against Claude Code's preview."""
    from prism.bench.metrics import NATIVE_PREVIEW_TOKENS

    store.log_event("r", "tool_result", "", call_id="a", tokens=10000, native_persisted=True)
    store.log_event("r", "transform", "m1b_pd_out", call_id="a", tokens_before=10000, tokens_after=900)
    store.log_event("r", "tool_result", "", call_id="b", tokens=4000)
    store.log_event("r", "transform", "m4_offload", call_id="b", tokens_before=4000, tokens_after=1000)
    m = run_metrics(store, "r")
    assert m["local_tokens_saved"] == 9100 + 3000
    assert m["transform_saved_vs_native"] == (NATIVE_PREVIEW_TOKENS - 900) + 3000

@pytest.mark.e2e
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_mock_bench_matrix_end_to_end(tmp_path):
    from prism.bench.runner import Bench

    bench = Bench(tmp_path / "out", mock=True)
    recs = bench.matrix(["log_triage", "bug_fix"], ["C0_baseline", "A_m4_dedupe"], 1, "claude-sonnet-4-5")
    assert [r["success"] for r in recs] == [True] * 4, [r["check_detail"] for r in recs]
    by = {(r["task"], r["condition"]): r["metrics"] for r in recs}
    assert by[("log_triage", "C0_baseline")]["transforms"] == {}
    assert by[("log_triage", "A_m4_dedupe")]["transforms"] == {"m4_offload": 1}
    # The 400KB `cat` exceeds Claude Code's native persistence threshold in both conditions.
    assert by[("log_triage", "C0_baseline")]["native_persisted_outputs"] == 1
    assert by[("log_triage", "A_m4_dedupe")]["native_persisted_outputs"] == 1
    assert all(r["harness_reported_cost_usd"] is not None for r in recs)
    lines = (tmp_path / "out" / "results.jsonl").read_text().splitlines()
    assert len(lines) == 4 and json.loads(lines[0])["versions"]["claude_code"]


def test_matrix_stops_on_usage_limit_and_resumes(tmp_path, monkeypatch):
    from prism.bench.runner import Bench

    bench = Bench(tmp_path / "out", mock=True)
    ran = []

    def fake_run(spec):
        ran.append(spec.condition)
        aborted = "rate_limited" if spec.condition == "C4_offload" and len(ran) < 4 else None
        rec = {"run_id": spec.condition, "task": spec.task, "condition": spec.condition,
               "harness": spec.harness, "rep": spec.rep, "model": spec.model, "aborted": aborted,
               "success": not aborted, "wall_s": 1, "metrics": {"cost_usd": 0.0, "api_calls": 1}}
        with open(bench.out / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        return rec

    monkeypatch.setattr(bench, "run", fake_run)
    conds = ["C0_baseline", "C1_pdout", "C4_offload", "C5_cache"]
    first = bench.matrix(["log_triage"], conds, 1, "m")
    assert [r["condition"] for r in first] == ["C0_baseline", "C1_pdout", "C4_offload"]
    second = bench.matrix(["log_triage"], conds, 1, "m", resume=True)
    assert [r["condition"] for r in second] == ["C4_offload", "C5_cache"]
    from prism.bench.report import load

    assert sorted(r["condition"] for r in load(bench.out)) == sorted(conds)  # aborted row dropped


def test_stalled_runs_are_flagged_and_excluded(store, tmp_path):
    from prism.bench.report import load

    for ts in (1000.0, 1002.0, 1000.0 + 9 * 3600):
        store.log_request("r", status=200, model="mock", input_tokens=1, cache_write_5m=0,
                          cache_write_1h=0, cache_read=0, output_tokens=1, cost_usd=0.0, ts=ts)
    m = run_metrics(store, "r")
    assert m["max_request_gap_s"] == 9 * 3600 - 2
    rec = {"task": "t", "condition": "c", "metrics": m}
    ok = {**rec, "metrics": {**m, "max_request_gap_s": 3.0}}
    (tmp_path / "results.jsonl").write_text(f"{json.dumps(rec)}\n{json.dumps(ok)}\n")
    assert len(load(tmp_path)) == 1


def test_live_pi_without_api_key_is_refused(monkeypatch, capsys):
    from prism.cli import main

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["bench", "run", "--harnesses", "claude_code,pi", "--tasks", "log_triage"]) == 2
    assert "subscription" in capsys.readouterr().out
