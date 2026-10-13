import json
import re
import shutil
import subprocess

import pytest

from prism.adapters.base import CLAUDE_CODE, PROXY_ONLY, capability_matrix
from prism.adapters.claude_code import launch
from prism.adapters.claude_code.hook import from_text, handle, to_text
from prism.adapters.mcp_generic import server as mcp
from prism.bench.mock_llm import MockLLM, start_in_thread
from prism.gateway.proxy import Gateway

READ_RESP = {"type": "text", "file": {"filePath": "/a.log", "content": "x", "numLines": 1,
                                      "startLine": 1, "totalLines": 1}}
BASH_RESP = {"stdout": "out", "stderr": "err", "interrupted": False, "isImage": False,
             "noOutputExpected": False}
GREP_RESP = {"mode": "content", "numFiles": 0, "filenames": [], "content": "a:1:x",
             "numLines": 1, "totalLines": 1}
GLOB_RESP = {"filenames": ["a"], "durationMs": 1, "numFiles": 1, "truncated": False}


def test_native_shapes_roundtrip():
    assert to_text("Read", READ_RESP) == "x"
    assert to_text("Bash", BASH_RESP) == "out\nerr"
    assert to_text("Grep", GREP_RESP) == "a:1:x"
    assert to_text("Glob", GLOB_RESP) is None
    assert to_text("mcp__s__t", [{"type": "text", "text": "m"}]) == "m"
    r = from_text("Read", READ_RESP, "l1\nl2")
    assert r["file"]["content"] == "l1\nl2" and r["file"]["numLines"] == 2
    assert READ_RESP["file"]["content"] == "x"  # original untouched
    b = from_text("Bash", BASH_RESP, "new")
    assert (b["stdout"], b["stderr"], b["isImage"]) == ("new", "", False)


def test_bash_persisted_output_read_in_full_and_dropped_on_rewrite(tmp_path):
    full = tmp_path / "tool-results" / "b1.txt"
    full.parent.mkdir()
    full.write_text("x" * 50_000)
    resp = {**BASH_RESP, "stdout": "x" * 30_000, "stderr": "", "persistedOutputPath": str(full),
            "persistedOutputSize": 50_000}
    assert len(to_text("Bash", resp)) == 50_000
    out = from_text("Bash", resp, "short")
    assert out["stdout"] == "short" and "persistedOutputPath" not in out


def test_native_expand_detected(make_session):
    s = make_session()
    handle(payload("PreToolUse", "Read",
                   {"file_path": r"C:\Users\u\.claude\projects\p\s\tool-results\b1.txt"}), s)
    assert s.store.events(s.run_id, "native_expand")[0]["module"] == "native_persist"


def test_shapes_mcp():
    assert from_text("mcp__s__t", [{"type": "text", "text": "m"}], "z") == [{"type": "text", "text": "z"}]


def payload(event, tool, inp, resp=None, tid="toolu_1"):
    p = {"hook_event_name": event, "tool_name": tool, "tool_input": inp, "tool_use_id": tid,
         "cwd": ".", "session_id": "s", "transcript_path": ""}
    if resp is not None:
        p["tool_response"] = resp
    return p


def test_post_hook_rewrites_large_read(make_session):
    s = make_session(modules={"m4_offload": {"variant": "dedupe", "threshold_tokens": 100}})
    big = "\n".join(f"INFO request {i} ok" for i in range(2000))
    resp = {**READ_RESP, "file": {**READ_RESP["file"], "content": big}}
    out = handle(payload("PostToolUse", "Read", {"file_path": "/a.log"}, resp), s)
    new = out["hookSpecificOutput"]["updatedToolOutput"]
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "prism_expand" in new["file"]["content"] and len(new["file"]["content"]) < len(big)
    assert s.store.events(s.run_id, "tool_result")[0]["data"]["tokens"] > 100


def test_post_hook_passthrough_when_small(make_session):
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    assert handle(payload("PostToolUse", "Bash", {"command": "ls"}, BASH_RESP), s) is None


def test_pre_hook_short_circuit_maps_to_deny(make_session, tmp_path):
    s = make_session(modules={"m5_result_cache": {"short_circuit": True}})
    s.workspace = str(tmp_path)
    big = "\n".join(f"test_{i} PASSED" for i in range(400))
    handle(payload("PostToolUse", "Bash", {"command": "pytest -q"},
                   {**BASH_RESP, "stdout": big, "stderr": ""}, "p1"), s)
    out = handle(payload("PreToolUse", "Bash", {"command": "pytest -q"}, tid="p2"), s)
    h = out["hookSpecificOutput"]
    assert h["permissionDecision"] == "deny" and "p1" in h["permissionDecisionReason"]


def test_mcp_server_protocol(make_session):
    s = make_session()
    s.store.put_artifact("ref_a", s.run_id, "m4_offload", "x", "hello\nworld")
    init = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-06-18"}}, s)
    assert init["result"]["capabilities"] == {"tools": {}}
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, s) is None
    tools = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, s)
    assert tools["result"]["tools"][0]["name"] == "prism_expand"
    call = mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "prism_expand", "arguments": {"ref": "ref_a", "lines": "2-2"}}}, s)
    assert call["result"]["content"][0]["text"] == "2: world"
    assert mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "nope"}, s)["error"]["code"] == -32601


def test_capability_matrix_reports_refusals():
    m = capability_matrix(["m2_masking", "m4_offload", "m5_result_cache"])
    assert m[CLAUDE_CODE.name] == {"m2_masking": [], "m4_offload": [], "m5_result_cache": []}
    assert m[PROXY_ONLY.name]["m4_offload"] == ["tool_output_rewrite"]
    assert m[PROXY_ONLY.name]["m2_masking"] == []


# -- end-to-end: real Claude Code binary against the offline mock ------------------------------

REF_RE = re.compile(r'ref="(ref_[0-9a-f]+)"')


def expanding_policy(log_path):
    """Read the big log; if the result carries a Prism ref, expand it; then answer."""

    def policy(body):
        msgs = body["messages"]
        turn = sum(1 for m in msgs if m["role"] == "assistant")
        if turn == 0:
            return {"tool_use": {"name": "Read", "input": {"file_path": str(log_path)}}}
        last = json.dumps(msgs[-1])
        m = REF_RE.search(last.replace('\\"', '"'))
        if turn == 1 and m:
            return {"tool_use": {"name": "mcp__prism__prism_expand",
                                 "input": {"ref": m.group(1), "query": "exhausted"}}}
        return {"text": "root cause: connection pool exhausted"}

    return policy


@pytest.mark.e2e
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_e2e_claude_code_hook_gateway_mcp(tmp_path, store):
    work = tmp_path / "work"
    work.mkdir()
    log = work / "app.log"
    lines = [f"2026-10-01T12:00:{i % 60:02d}Z INFO req={i} ok" for i in range(3000)]
    lines[2100] = "2026-10-01T12:35:00Z ERROR db pool: connection pool exhausted"
    log.write_text("\n".join(lines))
    cfg = tmp_path / "prism.json"
    cfg.write_text(json.dumps({"modules": {"m4_offload": {"variant": "dedupe"}}}))

    mock = MockLLM(expanding_policy(log))
    ms = mock.serve()
    start_in_thread(ms)
    gw = Gateway(store, upstream=f"http://127.0.0.1:{ms.server_port}")
    gs = gw.serve(port=0)
    start_in_thread(gs)
    store.register_run("e2e", config=json.loads(cfg.read_text()))
    env = launch.environment(f"http://127.0.0.1:{gs.server_port}", "e2e", store.path,
                             str(cfg), api_key="sk-test")
    cmd = launch.command("find the root cause in app.log", "claude-sonnet-4-5", env)
    try:
        p = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=240,
                           check=False)
    finally:
        gs.shutdown()
        ms.shutdown()
    assert p.returncode == 0, p.stderr[-2000:]
    result = json.loads(p.stdout)
    assert "connection pool exhausted" in result["result"]

    main = [r for r in mock.requests if r.get("tools")]
    assert len(main) == 3
    read_result = json.dumps(main[1]["messages"][-1])
    assert "prism_expand" in read_result and len(read_result) < len(log.read_text()) / 5
    expand_result = json.dumps(main[2]["messages"][-1])
    assert "connection pool exhausted" in expand_result

    rows = [r for r in store.requests("e2e") if r["status"] == 200]
    assert len(rows) >= 3 and all(r["cost_usd"] is not None for r in rows)
    assert store.events("e2e", "transform")[0]["module"] == "m4_offload"
    assert store.events("e2e", "expand")[0]["data"]["mode"] == "query"
    assert store.events("e2e", "hook_overhead")
