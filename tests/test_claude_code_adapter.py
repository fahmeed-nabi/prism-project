import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from prism.adapters.base import CLAUDE_CODE, PROXY_ONLY, capability_matrix
from prism.adapters.claude_code import launch
from prism.adapters.claude_code.hook import (
    from_text,
    handle,
    split_exit_line,
    to_text,
    unwrap,
    wrap,
)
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


def test_readback_of_a_persisted_output_reaches_the_planner(make_session, tmp_path):
    full = tmp_path / "persisted" / "b1.txt"  # recorded by path, not found by the pattern
    full.parent.mkdir()
    body = "\n".join(f"diff --git a/m{i}.py b/m{i}.py" for i in range(4000))
    full.write_text(body)
    s = make_session(modules={"m4_offload": {"variant": "dedupe", "threshold_tokens": 100}})
    s.config.planner = {"enabled": True, "readback": True}
    resp = {**BASH_RESP, "stdout": body[:30_000], "stderr": "", "persistedOutputPath": str(full),
            "persistedOutputSize": len(body)}
    handle(payload("PostToolUse", "Bash", {"command": "git diff"}, resp, "b1"), s)
    handle(payload("PreToolUse", "Read", {"file_path": str(full)}, tid="r1"), s)
    assert s.store.events(s.run_id, "native_expand")[0]["data"]["call_id"] == "r1"
    read = {**READ_RESP, "file": {**READ_RESP["file"], "filePath": str(full), "content": body}}
    handle(payload("PostToolUse", "Read", {"file_path": str(full)}, read, "r1"), s)
    plans = {e["data"]["call_id"]: e["data"] for e in s.store.events(s.run_id, "plan")}
    assert plans["b1"]["native_visible"] == 575 and not plans["b1"]["readback"]
    assert plans["r1"]["readback"] and plans["r1"]["content_class"] == "readback"
    assert plans["r1"]["base_class"] == "doc"


def test_wrap_roundtrip_and_exit_line():
    cmd = "pytest -q"
    assert unwrap(wrap(cmd)) == cmd and wrap(wrap(cmd)) == wrap(cmd)
    assert split_exit_line("out\nmore\n[exit code: 1]\n") == ("out\nmore", "[exit code: 1]")
    assert split_exit_line("no marker") == ("no marker", "")


def test_pre_hook_wraps_bash_only_when_tool_modules_active(make_session):
    on = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    out = handle(payload("PreToolUse", "Bash", {"command": "pytest -q", "description": "t"}), on)
    new = out["hookSpecificOutput"]["updatedInput"]
    assert new["command"] == wrap("pytest -q") and new["description"] == "t"
    off = make_session(run_id="r2")
    assert handle(payload("PreToolUse", "Bash", {"command": "ls"}), off) is None
    forced = make_session(run_id="r3")
    forced.config.adapters = {"claude_code": {"wrap_bash": True}}
    assert "updatedInput" in handle(payload("PreToolUse", "Bash", {"command": "ls"}), forced)["hookSpecificOutput"]
    bg = handle(payload("PreToolUse", "Bash", {"command": "sleep 9", "run_in_background": True}), on)
    assert bg is None


def test_post_hook_keeps_exit_line_outside_compression(make_session):
    s = make_session(modules={"m1b_pd_out": {"threshold_tokens": 100, "max_tier": 0}})
    big = "\n".join(f"FAIL test_{i} AssertionError: 1 != 2" for i in range(500)) + "\n[exit code: 1]\n"
    out = handle(payload("PostToolUse", "Bash", {"command": wrap("pytest")},
                         {**BASH_RESP, "stdout": big, "stderr": ""}), s)
    stdout = out["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
    assert stdout.endswith("[exit code: 1]") and "PD-Out" in stdout
    # modules saw the unwrapped command
    assert "__prism_rc" not in json.dumps(s.store.events(s.run_id, "transform"))


def test_failure_event_logged_not_rewritten(make_session):
    s = make_session(modules={"m4_offload": {"variant": "dedupe"}})
    p = payload("PostToolUseFailure", "Bash", {"command": "false"})
    p["error"] = "Exit code 1\n" + "boom\n" * 100
    assert handle(p, s) is None
    ev = s.store.events(s.run_id, "tool_result")[0]["data"]
    assert ev["failed"] and not ev["rewritable"]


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
    cmd = launch.command("claude-sonnet-4-5", env)
    try:
        p = subprocess.run(cmd, input="find the root cause in app.log", cwd=work, env=env,
                           capture_output=True, text=True, timeout=240, check=False)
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


@pytest.mark.e2e
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_e2e_failing_command_output_is_rewritable_via_wrapper(tmp_path, store):
    """A non-zero exit is a tool failure in Claude Code (no output rewrite possible); the wrapper
    turns it into a success that ends with the real exit code, so M4 can compress it."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "fail.py").write_text(
        "import sys\nfor i in range(3000):\n    print(f'FAIL test_{i}: AssertionError 1 != 2')\nsys.exit(3)\n")
    cfg = {"modules": {"m4_offload": {"variant": "dedupe"}}}
    script = [{"tool_use": {"name": "Bash", "input": {"command": "python fail.py", "description": "run"}}},
              {"text": "done"}]
    from prism.bench.mock_llm import script_policy

    mock = MockLLM(script_policy(script))
    ms = mock.serve()
    start_in_thread(ms)
    gw = Gateway(store, upstream=f"http://127.0.0.1:{ms.server_port}")
    gs = gw.serve(port=0)
    start_in_thread(gs)
    store.register_run("wrap", config=cfg)
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg))
    env = launch.environment(f"http://127.0.0.1:{gs.server_port}", "wrap", store.path,
                             str(cfg_path), api_key="sk-test")
    try:
        p = subprocess.run(launch.command("claude-sonnet-4-5", env), input="run it", cwd=work,
                           env=env, capture_output=True, text=True, timeout=240, check=False)
    finally:
        gs.shutdown()
        ms.shutdown()
    assert p.returncode == 0, p.stderr[-2000:]
    main = [r for r in mock.requests if r.get("tools")]
    seen = json.dumps(main[1]["messages"][-1])
    assert "[exit code: 3]" in seen and "prism_expand" in seen and "similar lines" in seen
    assert store.events("wrap", "transform")[0]["module"] == "m4_offload"


def test_command_keeps_the_prompt_and_long_configs_off_the_command_line(tmp_path):
    """A SWE-bench issue can be 25K characters and the MCP config carries the task text:
    Windows caps a command line at 32K, so the prompt goes over stdin and, given a directory,
    the settings and MCP config go by file."""
    env = launch.environment("http://127.0.0.1:1", "r1", str(tmp_path / "db"), task="x" * 30_000)
    inline = launch.command("m", env)
    assert inline[:2] == ["claude", "-p"] and "x" * 30_000 in inline[inline.index("--mcp-config") + 1]
    cmd = launch.command("m", env, config_dir=tmp_path)
    assert sum(map(len, cmd)) < 2_000 and "x" * 100 not in " ".join(cmd)
    mcp = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text(encoding="utf-8"))
    assert mcp["mcpServers"]["prism"]["env"]["PRISM_TASK"] == "x" * 30_000
    hooks = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text(encoding="utf-8"))["hooks"]
    assert set(hooks) == {"PreToolUse", "PostToolUse", "PostToolUseFailure"}
