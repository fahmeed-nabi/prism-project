import json
import re
import shutil
import subprocess

import pytest

from prism.adapters.claude_code import launch as cc_launch
from prism.adapters.pi import launch as pi_launch
from prism.adapters.pi.bridge import handle
from prism.bench.mock_llm import MockLLM, start_in_thread
from prism.gateway.proxy import Gateway

PI = pi_launch.pi_binary()
needs_pi = pytest.mark.skipif(PI is None, reason="Pi not installed (LOCALAPPDATA/prism/pi or PRISM_PI_BIN)")


def big_text(n=2000):
    return "\n".join(f"INFO request {i} ok" for i in range(n))


def test_bridge_tool_result_rewrite_and_expand(make_session):
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    out = handle({"event": "tool_result", "tool": "bash", "call_id": "c1",
                  "input": {"command": "cat log"}, "text": big_text(), "is_error": False}, s)
    ref = re.search(r'ref="(ref_[0-9a-f]+)"', out["text"]).group(1)
    assert handle({"event": "expand", "ref": ref, "lines": "1-1"}, s)["text"] == "1: INFO request 0 ok"
    ev = s.store.events(s.run_id, "tool_result")[0]["data"]
    assert ev["tool_kind"] == "shell" and not ev["failed"]


def test_bridge_rewrites_failed_results_directly(make_session):
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    out = handle({"event": "tool_result", "tool": "bash", "call_id": "c1", "input": {"command": "t"},
                  "text": big_text() + "\nCommand exited with code 1", "is_error": True}, s)
    assert "prism_expand" in out["text"]


def test_bridge_reads_full_output_from_truncation_notice(make_session, tmp_path):
    full = tmp_path / "pi-bash-x.log"
    full.write_text(big_text(3000))
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    tail = big_text(10) + f"\n\n[Showing lines 1001-3000 of 3000. Full output: {full}]"
    handle({"event": "tool_result", "tool": "bash", "call_id": "c1", "input": {"command": "t"},
            "text": tail, "is_error": True}, s)
    ev = s.store.events(s.run_id, "tool_result")[0]["data"]
    assert ev["native_persisted"] and ev["tokens"] > 10_000


def test_bridge_detects_readback_of_full_output(make_session, tmp_path):
    full = tmp_path / "pi-bash-y.log"
    full.write_text(big_text(3000))
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    s.config.planner = {"enabled": True, "readback": True}
    handle({"event": "tool_result", "tool": "bash", "call_id": "c1", "input": {"command": "t"},
            "text": "", "full_output_path": str(full), "is_error": False}, s)
    handle({"event": "tool_call", "tool": "read", "call_id": "c2", "input": {"path": str(full)}}, s)
    assert s.store.events(s.run_id, "native_expand")[0]["data"]["call_id"] == "c2"
    assert s.store.events(s.run_id, "tool_call")[0]["data"]["source"] == f"read:{full}"
    handle({"event": "tool_result", "tool": "read", "call_id": "c2", "input": {"path": str(full)},
            "text": big_text(3000), "is_error": False}, s)
    plans = {e["data"]["call_id"]: e["data"] for e in s.store.events(s.run_id, "plan")}
    assert plans["c2"]["readback"] and not plans["c1"]["readback"]


def test_bridge_short_circuit_maps_to_block(make_session, tmp_path):
    s = make_session(modules={"m5_result_cache": {"short_circuit": True}})
    s.workspace = str(tmp_path)
    handle({"event": "tool_result", "tool": "bash", "call_id": "p1", "input": {"command": "pytest -q"},
            "text": big_text(400), "is_error": False}, s)
    out = handle({"event": "tool_call", "tool": "bash", "call_id": "p2", "input": {"command": "pytest -q"}}, s)
    assert out["block"] and "p1" in out["reason"]


def test_translate_steps_to_pi_tools():
    assert pi_launch.translate_step({"tool_use": {"name": "Read", "input": {"file_path": "/a"}}}) == \
        {"tool_use": {"name": "read", "input": {"path": "/a"}}}
    e = pi_launch.translate_step({"tool_use": {"name": "Edit", "input": {
        "file_path": "/a", "old_string": "x", "new_string": "y"}}})
    assert e["tool_use"]["input"]["edits"] == [{"oldText": "x", "newText": "y"}]
    assert pi_launch.translate_step({"text": "t"}) == {"text": "t"}


# -- the spec's demo: the same optimization, same config line, through both harnesses ----------

REF_RE = re.compile(r'ref=\\?"(ref_[0-9a-f]+)')


def _policy(shell_tool):
    def policy(body):
        msgs = body["messages"]
        turn = sum(1 for m in msgs if m["role"] == "assistant")
        if turn == 0:
            return {"tool_use": {"name": shell_tool, "input": {"command": "cat app.log"}}}
        return {"text": "done"}
    return policy


def _run_harness(harness, tmp_path, store, cfg):
    work = tmp_path / harness
    work.mkdir()
    lines = [f"2026-10-01T12:00:{i % 60:02d}Z INFO req={i} ok" for i in range(3000)]
    lines[2100] = "2026-10-01T12:35:00Z ERROR db pool: connection pool exhausted"
    (work / "app.log").write_text("\n".join(lines))
    mock = MockLLM(_policy("Bash" if harness == "claude_code" else "bash"))
    ms = mock.serve()
    start_in_thread(ms)
    gw = Gateway(store, upstream=f"http://127.0.0.1:{ms.server_port}")
    gs = gw.serve(port=0)
    start_in_thread(gs)
    store.register_run(harness, config=cfg)
    cfg_path = tmp_path / f"{harness}.json"
    cfg_path.write_text(json.dumps(cfg))
    base = f"http://127.0.0.1:{gs.server_port}"
    if harness == "claude_code":
        env = cc_launch.environment(base, harness, store.path, str(cfg_path), api_key="sk-test")
        cmd, stdin = cc_launch.command("claude-sonnet-4-5", env), "check app.log"
    else:
        env = pi_launch.environment(base, harness, store.path, str(cfg_path), api_key="sk-test")
        cmd, stdin = pi_launch.command("check app.log", "claude-sonnet-4-5"), None
    try:
        p = subprocess.run(cmd, input=stdin, cwd=work, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, check=False)
    finally:
        gs.shutdown()
        ms.shutdown()
    assert p.returncode == 0, p.stderr[-1500:]
    main = [r for r in mock.requests if r.get("tools")]
    blk = next(b for b in main[1]["messages"][-1]["content"] if b.get("type") == "tool_result")
    c = blk["content"]
    return c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c)


@pytest.mark.e2e
@needs_pi
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_same_module_same_config_both_harnesses(tmp_path, store):
    cfg = {"modules": {"m4_offload": {"variant": "dedupe"}}}
    seen = {h: _run_harness(h, tmp_path, store, cfg) for h in ("claude_code", "pi")}
    for h, text in seen.items():
        assert "connection pool exhausted" in text, h
        assert "prism_expand" in text and "similar lines" in text, h
        assert store.events(h, "transform")[0]["module"] == "m4_offload"
        assert all(r["cost_usd"] is not None for r in store.requests(h))
    # Identical module code on identical input -> identical model-visible body (refs differ by run).
    norm = {h: REF_RE.sub("ref", t).split("[Prism:")[0] for h, t in seen.items()}
    assert norm["claude_code"] == norm["pi"]


@pytest.mark.e2e
@needs_pi
def test_mock_bench_on_pi(tmp_path):
    from prism.bench.runner import Bench

    recs = Bench(tmp_path / "out", mock=True).matrix(
        ["log_triage", "bug_fix"], ["C0_baseline", "A_m4_dedupe"], 1, "claude-sonnet-4-5", ("pi",))
    assert [r["success"] for r in recs] == [True] * 4, [r["check_detail"] for r in recs]
    by = {(r["task"], r["condition"]): r["metrics"] for r in recs}
    assert by[("bug_fix", "A_m4_dedupe")]["transforms"] == {"m4_offload": 1}  # failing run, no wrapper
