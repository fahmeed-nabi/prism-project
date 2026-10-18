import json
import urllib.request

import pytest

from prism.bench.mock_llm import MockLLM, start_in_thread
from prism.bench.recovery import (
    D7,
    H5,
    Plan,
    RecoveryPolicy,
    StopMatrix,
    classify,
    limit_wait,
    runner_lock,
)
from prism.bench.runner import Bench
from prism.gateway.proxy import Gateway

NOW = 1_800_000_000.0
P = RecoveryPolicy()


def test_classify():
    ok = {"is_error": False}
    assert classify(True, ok, [200, 200], [], 5, 300) is None
    assert classify(False, ok, [200, 200], [], 5, 300) is None  # a genuine task failure stands
    assert classify(False, {"api_error_status": 429}, [200], [], 5, 300) == "rate_limited"
    assert classify(False, ok, [200, 429], [], 5, 300) == "rate_limited"
    assert classify(False, ok, [200], [429], 5, 300) == "rate_limited"
    assert classify(True, ok, [200, 200], [], 9000, 300) == "stalled"  # cost invalid even if solved
    assert classify(False, {"api_error_status": 529}, [200], [], 5, 300) == "api_error"
    assert classify(False, {}, [], [], 0, 300) == "harness_error"  # never reached the model


def test_limit_wait():
    h = {H5 + "utilization": "0.40", H5 + "reset": str(NOW + 3600), D7 + "utilization": "0.2",
         D7 + "reset": str(NOW + 86400)}
    assert limit_wait(h, P, NOW) is None
    wait, why = limit_wait({**h, H5 + "utilization": "0.93"}, P, NOW)
    assert wait == 3600 + P.margin_s and "93%" in why
    assert limit_wait({**h, H5 + "status": "rejected"}, P, NOW)[0] == 3600 + P.margin_s
    # the window the header describes has already reset: go
    assert limit_wait({**h, H5 + "utilization": "0.99", H5 + "reset": str(NOW - 10)}, P, NOW) is None
    # a 429 without headers waits the default
    assert limit_wait(None, P, NOW, after_429=True)[0] == P.default_wait_s + P.margin_s
    with pytest.raises(StopMatrix, match="weekly"):
        limit_wait({**h, D7 + "status": "rejected"}, P, NOW)
    with pytest.raises(StopMatrix, match="exceeds"):
        limit_wait({**h, H5 + "utilization": "1.0", H5 + "reset": str(NOW + 7 * 3600)}, P, NOW)


def test_runner_lock_is_exclusive(tmp_path):
    with runner_lock(tmp_path), pytest.raises(RuntimeError, match="another runner"), \
            runner_lock(tmp_path):
        pass
    with runner_lock(tmp_path):  # released on exit
        pass


def test_plan_roundtrip_and_order(tmp_path):
    plan = Plan("m", 2, ["claude_code"], [{"task": "a", "conditions": ["C0", "C1"]},
                                          {"task": "b", "conditions": ["C0"]}])
    plan.save(tmp_path / "plan.json")
    assert Plan.load(tmp_path / "plan.json") == plan
    assert list(plan.specs())[:4] == [("a", "C0", "claude_code", 0, "m"), ("a", "C1", "claude_code", 0, "m"),
                                      ("b", "C0", "claude_code", 0, "m"), ("a", "C0", "claude_code", 1, "m")]


def test_gateway_logs_ratelimit_headers(store):
    mock = MockLLM()
    mock.extra_headers = {"anthropic-ratelimit-unified-5h-utilization": "0.42", "x-other": "1"}
    ms = mock.serve()
    start_in_thread(ms)
    gs = Gateway(store, upstream=f"http://127.0.0.1:{ms.server_port}").serve(port=0)
    start_in_thread(gs)
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{gs.server_port}/run/r1/v1/messages", method="POST",
            data=json.dumps({"model": "m", "max_tokens": 5, "messages": [
                {"role": "user", "content": "hi"}]}).encode(),
            headers={"content-type": "application/json"})
        urllib.request.urlopen(req).read()
    finally:
        gs.shutdown()
        ms.shutdown()
    ev = store.last_event("ratelimit")
    assert ev["run_id"] == "r1" and ev["data"]["status"] == 200
    assert ev["data"]["headers"] == {"anthropic-ratelimit-unified-5h-utilization": "0.42"}


class FakeClock:
    def __init__(self):
        self.t = NOW
        self.slept = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept += s
        self.t += s


def _bench(tmp_path, outcomes):
    """A live-mode Bench whose runs follow ``outcomes`` per condition (list of aborted values)."""
    bench = Bench(tmp_path / "out", mock=False, api_key="sk-test")
    clock = FakeClock()
    bench.sleep, bench.now = clock.sleep, clock.now
    attempts = []

    def fake_run(spec):
        seq = outcomes[spec.condition]
        aborted = seq[min(len([a for a in attempts if a == spec.condition]), len(seq) - 1)]
        attempts.append(spec.condition)
        if aborted == "rate_limited":  # the gateway would have logged the limit headers
            bench.store.log_event("run", "ratelimit", "", status=429, headers={
                H5 + "status": "rejected", H5 + "reset": str(clock.t + 1800)})
        rec = {"run_id": spec.condition, "task": spec.task, "condition": spec.condition,
               "harness": spec.harness, "rep": spec.rep, "model": spec.model, "aborted": aborted,
               "success": aborted is None, "wall_s": 1, "metrics": {"cost_usd": 0.0, "api_calls": 1}}
        with open(bench.out / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        return rec

    bench.run = fake_run
    return bench, clock, attempts


def test_matrix_waits_out_usage_limit_and_retries_transient_errors(tmp_path):
    bench, clock, attempts = _bench(tmp_path, {
        "C0": [None],
        "C1": ["rate_limited", None],  # waits for the reset, then succeeds
        "C2": ["stalled", "api_error", None],  # two retries, then succeeds
        "C3": ["harness_error"],  # never recovers: give up after retries, move on
        "C4": [None],
    })
    recs = bench.execute(Plan.grid(["t"], ["C0", "C1", "C2", "C3", "C4"], 1, "m"))
    assert attempts == ["C0", "C1", "C1", "C2", "C2", "C2", "C3", "C3", "C3", "C4"]
    assert [r["aborted"] for r in recs] == [None, None, None, "harness_error", None]
    assert clock.slept >= 1800  # slept until the 5-hour window reset
    # resume re-runs only what has no successful record
    attempts.clear()
    bench.execute(Plan.load(bench.out / "plan.json"), resume=True)
    assert attempts == ["C3", "C3", "C3"]


def test_matrix_paces_before_starting_and_stops_on_weekly_limit(tmp_path, capsys):
    bench, clock, attempts = _bench(tmp_path, {"C0": [None], "C1": [None]})
    bench.store.log_event("old", "ratelimit", "", status=200, headers={
        H5 + "utilization": "0.95", H5 + "reset": str(NOW + 600)})
    bench.execute(Plan.grid(["t"], ["C0"], 1, "m"))
    assert attempts == ["C0"] and clock.slept >= 600  # paused before the run, not mid-run
    bench.store.log_event("old", "ratelimit", "", status=200, headers={
        D7 + "status": "rejected", D7 + "reset": str(clock.t + 3 * 86400)})
    bench.execute(Plan.grid(["t"], ["C0", "C1"], 1, "m"), resume=True)
    assert attempts == ["C0"]  # nothing started
    assert "weekly usage window" in capsys.readouterr().out


def test_torn_results_line_is_rerun(tmp_path):
    bench, _, attempts = _bench(tmp_path, {"C0": [None], "C1": [None]})
    bench.execute(Plan.grid(["t"], ["C0", "C1"], 1, "m"))
    path = bench.out / "results.jsonl"
    lines = path.read_text().splitlines()
    path.write_text(lines[0] + "\n" + lines[1][:25])  # killed mid-write
    attempts.clear()
    bench.execute(Plan.load(bench.out / "plan.json"), resume=True)
    assert attempts == ["C1"]


def test_keep_awake_is_reentrant_and_releases():
    from prism.bench.recovery import keep_awake

    with keep_awake(), keep_awake():
        pass
