import json
import shutil

import pytest

from prism.bench.conditions import CONDITIONS, config_for
from prism.bench.metrics import run_metrics
from prism.bench.report import bootstrap_ci, summarize
from prism.bench.tasks import SYNTHETIC, TASKS
from prism.bench.tasks.base import ANSWER_FILE, state_digest
from prism.bench.tasks.bug_fix import BugFix
from prism.bench.tasks.repo_qa import CALLERS, TARGET, TARGET_FN


@pytest.mark.parametrize("task_id", sorted(SYNTHETIC))  # SWE-bench tasks need their repos: test_swe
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


def test_suite_fix_needs_all_three_fixes(tmp_path):
    from prism.bench.tasks.suite_fix import SuiteFix, run_tests

    t = SuiteFix()
    t.setup(tmp_path)
    first = run_tests(tmp_path)
    assert first.returncode != 0 and len(first.stderr) > 100_000  # a large, unavoidable report
    fixes = [("units.py", "KG_PER_UNIT[dst] / KG_PER_UNIT[src]", "KG_PER_UNIT[src] / KG_PER_UNIT[dst]"),
             ("dates.py", ("    if day <= 12:  # ambiguous: assume the US order\n"
              "        day, month = month, day\n"), ""),
             ("skus.py", "ch.isalpha()", "ch.isalnum()")]
    for i, (f, old, new) in enumerate(fixes):
        p = tmp_path / "intake" / f
        p.write_text(p.read_text().replace(old, new))
        assert t.check(tmp_path, "").success == (i == len(fixes) - 1)
    (tmp_path / "tests" / "test_intake.py").write_text("")
    assert not t.check(tmp_path, "").success  # emptied tests do not count


def test_doc_qa_answer_and_checker(tmp_path):
    from prism.bench.tasks.doc_qa import DocQA

    t = DocQA()
    t.setup(tmp_path)
    text = (tmp_path / "handbook" / "tariff-handbook.md").read_text()
    assert len(text) > 120_000 and "| Orbital Freight | AC-48213 | GL7M |" in text
    assert sum("Orbital Freight" in line for line in text.splitlines()) == 1
    exp = t.expected()
    (tmp_path / ANSWER_FILE).write_text(f"{exp:,.2f}")
    assert t.check(tmp_path, "").success
    # the tempting mistakes: Gold rate (ignoring the migration rule), no discount, no surcharge
    w = t._world()
    for wrong in (1240 * w["ground"]["Gold"]["F"] * 0.93 * 1.18, 1240 * w["ground"]["Silver"]["F"] * 1.18,
                  1240 * w["ground"]["Silver"]["F"] * 0.93):
        (tmp_path / ANSWER_FILE).write_text(f"{wrong:.2f}")
        assert not t.check(tmp_path, "").success


def test_diff_review_has_exactly_one_behavior_change(tmp_path):
    import itertools
    import subprocess

    from prism.bench.tasks.diff_review import DiffReview

    t = DiffReview()
    t.setup(tmp_path)

    def git(*a):
        return subprocess.run(["git", *a], cwd=tmp_path, capture_output=True, text=True, check=True).stdout

    assert len(git("show", "HEAD")) > 80_000

    def load(rev):
        out = {}
        for f in git("ls-tree", "-r", "--name-only", rev).split():
            if not f.endswith("__init__.py"):
                ns = {}
                exec(git("show", f"{rev}:{f}"), ns)  # noqa: S102 - generated task code
                out.update({(f, k): v for k, v in ns.items() if callable(v) and not k.startswith("_")})
        return out

    old, new = load("HEAD~1"), load("HEAD")
    changed = {key for key in old for lim, k, r in itertools.product([10, 100], [0.25, 0.5, 0.75, 1.5, 2], [0.5, 2.0])
               for am in (lim * (1 + k), lim * k, lim, 3 * lim) if old[key](am, lim, r) != new[key](am, lim, r)}
    assert changed == {t.target}
    (tmp_path / ANSWER_FILE).write_text(":".join(t.target))
    assert t.check(tmp_path, "").success
    (tmp_path / ANSWER_FILE).write_text(f"{t.target[0]}:some_other_function")
    assert not t.check(tmp_path, "").success


def test_lock_leak_hides_the_leak_behind_a_later_suspect(tmp_path):
    import re

    from prism.bench.tasks.lock_leak import REINDEX_AT, LockLeak

    t = LockLeak()
    sim = t.simulate()
    timeouts = [j["arrive"] for j in sim["jobs"] if j["start"] is None]
    assert timeouts and min(timeouts) >= REINDEX_AT  # nothing fails until the reindex
    t.setup(tmp_path)
    inv = [line for f in sorted((tmp_path / "logs").iterdir())
           for line in f.read_text().splitlines() if "name=inventory " in line]
    assert 20_000 < sum(len(x) + 1 for x in inv) < 30_000  # large, below Claude Code's persist limit
    taken = {re.search(r"job=(job-\w+)", x).group(1) for x in inv if "acquired" in x}
    returned = {re.search(r"job=(job-\w+)", x).group(1) for x in inv if "released" in x}
    assert taken - returned == {t.key}
    first_timeout = next(x for x in sorted(inv) if "timeout" in x)
    last = [x for x in sorted(inv) if "acquired" in x and x < first_timeout][-1]
    assert sim["reindex"] in last  # the obvious suspect is the wrong one
    (tmp_path / ANSWER_FILE).write_text(sim["reindex"])
    assert not t.check(tmp_path, "").success
    (tmp_path / ANSWER_FILE).write_text(t.key)
    assert t.check(tmp_path, "").success


def test_sla_credit_every_rule_matters(tmp_path):
    from prism.bench.tasks.sla_credit import CUSTOMER, SLACredit

    t = SLACredit()
    assert t.downtime_minutes() == 120 and t.expected() == 1845.00
    t.setup(tmp_path)
    for name in ("service-level-agreement.md", "incidents-2026-09.md", "customers.md"):
        assert len((tmp_path / "docs" / name).read_text()) > 20_000
    register = (tmp_path / "docs" / "customers.md").read_text()
    assert f"| {CUSTOMER['name']} | Business | eu-west | Compute, Queue | 18,450.00 |" in register
    (tmp_path / ANSWER_FILE).write_text("1845.00")
    assert t.check(tmp_path, "").success
    (tmp_path / ANSWER_FILE).write_text("2105.00")  # add-on wrongly in the credit base
    assert not t.check(tmp_path, "").success


def test_api_changes_signature_diff_is_exactly_the_expected_set(tmp_path):
    import ast
    import subprocess

    from prism.bench.tasks.api_changes import CHANGED, APIChanges

    t = APIChanges()
    t.setup(tmp_path)

    def git(*a):
        return subprocess.run(["git", *a], cwd=tmp_path, capture_output=True, text=True, check=True).stdout

    def sigs(tag):
        out = {}
        for f in git("ls-tree", "--name-only", f"{tag}:acme").split():
            for node in ast.parse(git("show", f"{tag}:acme/{f}")).body:
                if isinstance(node, ast.FunctionDef):
                    a = node.args
                    out[node.name] = ([p.arg for p in a.args], [ast.unparse(d) for d in a.defaults],
                                      [(p.arg, d and ast.unparse(d)) for p, d in zip(a.kwonlyargs, a.kw_defaults)])
        return out

    old, new = sigs("v2.0"), sigs("v2.1")
    changed = {n for n in old if old[n] != new[n] and not n.startswith("_")}
    assert changed == CHANGED and "_normalize_row" in {n for n in old if old[n] != new[n]}
    assert len(git("diff", "v2.0", "v2.1")) > 60_000
    (tmp_path / ANSWER_FILE).write_text("\n".join(sorted(CHANGED)))
    assert t.check(tmp_path, "").success
    (tmp_path / ANSWER_FILE).write_text("\n".join(sorted(CHANGED | {"rotate_keys"})))  # reverted
    assert not t.check(tmp_path, "").success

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


def test_report_stratifies_by_subagent_use_and_takes_a_baseline(store, tmp_path):
    """repo_qa: the agent's own choice to spawn a subagent doubles a run's cost."""
    import json

    from prism.bench.report import load, markdown

    store.log_event("t.C7.h.r0", "tool_call", "", tool="Agent", call_id="a")
    store.log_event("t.C7.h.r0", "tool_call", "", tool="Read", call_id="b")
    assert run_metrics(store, "t.C7.h.r0")["subagents"] == 1
    runs = [("C0_recheck", 0, 0.10), ("C0_recheck", 1, 0.10), ("C7", 0, 0.22), ("C7", 1, 0.09)]
    lines = [json.dumps({"run_id": f"t.{c}.h.r{rep}", "task": "t", "harness": "h", "condition": c,
                         "rep": rep, "success": True, "wall_s": 1, "harness_reported_cost_usd": None,
                         "metrics": {"cost_usd": cost, "cache_hit_rate": 0.9, "api_calls": 5,
                                     "peak_context_tokens": 1, "local_tokens_saved": 0,
                                     "recovery_debt_tokens": 0, "expands": 0, "transforms": {}}})
             for c, rep, cost in runs]  # written before the metric existed: backfilled from the store
    (tmp_path / "results.jsonl").write_text("\n".join(lines), encoding="utf-8")
    rows = {r["condition"]: r for r in summarize(load(tmp_path), baseline="C0_recheck")}
    assert rows["C7"]["delta_cost_pct"] == pytest.approx(55.0)  # all runs: looks like a regression
    assert rows["C7"]["subagent_runs"] == 1
    assert rows["C7"]["delta_no_subagent_pct"] == pytest.approx(-10.0)
    assert "Δcost vs C0_recheck" in markdown(list(rows.values()))


def test_report_shows_the_decisions_behind_a_planner_cell(store, tmp_path):
    """F27: a Planner cell's effect is read next to its decisions; none means a baseline in disguise."""
    import json

    from prism.bench.report import decisions_cell, load, markdown

    for cid, chosen in (("a", "m3_delegate"), ("b", "m3_delegate"), ("c", "leave")):
        store.log_event("t.C7_planner.h.r0", "plan", chosen if chosen != "leave" else "",
                        call_id=cid, chosen=chosen)
    store.log_event("t.C7_planner.h.r1", "plan", "m3_delegate", call_id="d", chosen="m3_delegate")
    lines = [json.dumps({"run_id": f"{task}.{c}.h.r{rep}", "task": task, "harness": "h", "condition": c,
                         "rep": rep, "success": True, "wall_s": 1, "harness_reported_cost_usd": None,
                         "metrics": {"cost_usd": 0.1, "cache_hit_rate": 0.9, "api_calls": 5, "subagents": 0,
                                     "peak_context_tokens": 1, "local_tokens_saved": 0,
                                     "recovery_debt_tokens": 0, "expands": 0, "transforms": {}}})
             for task, c, rep in (("t", "C0_baseline", 0), ("t", "C0_baseline", 1), ("t", "C7_planner", 0),
                                  ("t", "C7_planner", 1), ("u", "C0_baseline", 0), ("u", "C7_planner", 0))]
    (tmp_path / "results.jsonl").write_text("\n".join(lines), encoding="utf-8")
    rows = {(r["task"], r["condition"]): r for r in summarize(load(tmp_path))}
    assert rows[("t", "C7_planner")]["decisions"] == {"m3_delegate": 3, "leave": 1}
    assert decisions_cell(rows[("t", "C7_planner")]) == "m3_delegate 3, leave 1 (2/2 runs)"
    assert decisions_cell(rows[("u", "C7_planner")]) == "**none**"  # no large output: no decision
    assert decisions_cell(rows[("u", "C0_baseline")]) == "—"
    assert "| Planner decisions |" in markdown(list(rows.values()))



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


def test_backfill_targets_from_claude_code_transcripts(store, tmp_path):
    from prism.adapters.claude_code.hook import WRAP_SUFFIX
    from prism.bench.backfill import backfill, slug

    rid = "doc_qa.C0_baseline.claude_code.r0.abc123"
    store.register_run(rid, config={}, meta={})
    for cid, tool in (("toolu_1", "Bash"), ("toolu_2", "Read"), ("toolu_3", "Grep"), ("toolu_4", "Grep")):
        store.log_event(rid, "tool_call", "", tool=tool, call_id=cid, tool_kind="shell")
    work = rf"C:\x\runs\{rid}\work"  # short: the folder name must stay under Windows' MAX_PATH
    assert slug(work) == "C--x-runs-doc-qa-C0-baseline-claude-code-r0-abc123-work"
    project = tmp_path / "projects" / slug(work)
    project.mkdir(parents=True)
    (project / "sub").mkdir()
    blocks = [{"type": "tool_use", "id": "toolu_1", "name": "Bash",
               "input": {"command": "git diff HEAD~1" + WRAP_SUFFIX}},
              {"type": "text", "text": "reading"},
              {"type": "tool_use", "id": "toolu_2", "name": "Read",
               "input": {"file_path": "/w/handbook.md", "offset": 200, "limit": 50}}]
    lines = [json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}),
             "not json",
             json.dumps({"type": "assistant", "message": {"role": "assistant", "content": blocks}})]
    (project / "s1.jsonl").write_text("\n".join(lines), encoding="utf-8")
    sub = [{"type": "tool_use", "id": "toolu_4", "name": "Grep", "input": {"pattern": "def apply"}}]
    (project / "sub" / "agent-1.jsonl").write_text(json.dumps(  # a subagent's transcript
        {"type": "assistant", "message": {"role": "assistant", "content": sub}}), encoding="utf-8")
    counts = backfill(store, tmp_path / "projects")
    assert counts == {"runs": 1, "events": 4, "filled": 3, "no_transcript": 0, "unmatched": 1}
    ev = {e["data"]["call_id"]: e["data"] for e in store.events(rid, "tool_call")}
    assert ev["toolu_1"]["source"] == "shell:git diff HEAD~1"  # the wrapper is not the agent's
    assert ev["toolu_2"]["target"] == "/w/handbook.md [lines 200+50]"
    assert ev["toolu_2"]["source"] == "read:/w/handbook.md" and "source" not in ev["toolu_3"]
    assert ev["toolu_4"]["source"] == "Grep:pattern=def apply"
    assert backfill(store, tmp_path / "projects")["filled"] == 0  # idempotent


def test_live_pi_without_api_key_is_refused(monkeypatch, capsys):
    from prism.cli import main

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["bench", "run", "--harnesses", "claude_code,pi", "--tasks", "log_triage"]) == 2
    assert "subscription" in capsys.readouterr().out
