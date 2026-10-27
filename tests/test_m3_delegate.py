import json
import shutil

import pytest

from prism.bench.mock_llm import MockLLM, start_in_thread
from prism.core.runtime import Runtime
from prism.core.types import Capability, ToolCall, ToolResult
from prism.gateway.proxy import Gateway
from prism.modules.m3_delegate import Delegate, content_class

pytest.importorskip("anthropic")

ALL = set(Capability)


def res(tool, kind, args, text, err=False, cid="c1"):
    return ToolResult(ToolCall(tool, args, cid, kind), text, err)


def big(n=3000, word="INFO ok"):
    return "\n".join(f"{word} {i}" for i in range(n))


def test_content_classes():
    assert content_class(ToolCall("Read", {"file_path": "/a/b.py"}, "c", "read"), "x") == "code"
    assert content_class(ToolCall("Read", {"file_path": "/a/orders.json"}, "c", "read"), "x") == "data"
    assert content_class(ToolCall("Bash", {"command": "cat logs/api.log"}, "c", "shell"), "x") == "log"
    assert content_class(ToolCall("Bash", {"command": "python -m pytest -q"}, "c", "shell"), "x") == "test_output"
    assert content_class(ToolCall("Grep", {"pattern": "x"}, "c", "search"), "x") == "search"
    # a diff command's output, whatever paths the command names (F36); a diff read back from a
    # persisted .txt file keeps its file class
    for cmd in ("git diff HEAD~1 HEAD", "git diff v2.0 v2.1 -- acme/accounts.py acme/audits.py",
                "git show HEAD", "cd repo && git log -p -3", "diff -u a.py b.py"):
        assert content_class(ToolCall("Bash", {"command": cmd}, "c", "shell"), "diff --git") == "diff", cmd
    assert content_class(ToolCall("Bash", {"command": "git status && git diffstat.py"}, "c", "shell"), "") == "code"
    assert content_class(ToolCall("Read", {"file_path": "/s/tool-results/b1.txt"}, "c", "read"), "diff --git") == "doc"


def test_task_class_policy(make_session):
    s = make_session()
    d = Delegate()
    assert d.decide(res("Bash", "shell", {"command": "cat logs/api.log"}, big()), s)[0]
    assert not d.decide(res("Read", "read", {"file_path": "/src/app.py"}, big()), s)[0]  # code
    assert not d.decide(res("Bash", "shell", {"command": "pytest"}, big()), s)[0]  # debugging
    assert not d.decide(res("Bash", "shell", {"command": "cat a.log"}, big(), err=True), s)[0]
    assert not d.decide(res("Bash", "shell", {"command": "cat a.log"}, "short"), s)[0]
    # an edited file joins the working set and is never delegated afterwards
    d.on_tool_call(ToolCall("Edit", {"file_path": "/d/notes.md"}, "e1", "write"), s)
    assert not d.decide(res("Read", "read", {"file_path": "/d/notes.md"}, big()), s)[0]


def test_lines_baseline_policy(make_session):
    s = make_session()
    d = Delegate(variant="lines")
    assert d.decide(res("Read", "read", {"file_path": "/src/app.py"}, big(400)), s)[0]  # code too
    assert not d.decide(res("Read", "read", {"file_path": "/src/app.py"}, big(100)), s)[0]
    assert not d.decide(res("Bash", "shell", {"command": "cat a.log"}, big(5000)), s)[0]  # reads only


def test_worker_call_through_gateway_is_logged_as_worker(make_session, store, monkeypatch):
    mock = MockLLM(side_policy=lambda body: {"text": "L1778: ERROR pool exhausted (verbatim)"})
    ms = mock.serve()
    start_in_thread(ms)
    gw = Gateway(store, upstream=f"http://127.0.0.1:{ms.server_port}")
    gs = gw.serve(port=0)
    start_in_thread(gs)
    s = make_session(modules={"m3_delegate": {}}, task="why do orders fail")
    monkeypatch.setenv("PRISM_GATEWAY_URL", f"http://127.0.0.1:{gs.server_port}/run/{s.run_id}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    try:
        rt = Runtime.build(s, ALL, layer="tool")
        out = rt.on_tool_result(res("Bash", "shell", {"command": "cat logs/api.log"}, big()))
    finally:
        gs.shutdown()
        ms.shutdown()
    assert "worker model (claude-haiku-5-5)" in out.text and "pool exhausted" in out.text
    assert 'prism_expand(ref="' in out.text
    sent = mock.requests[-1]
    assert sent["model"] == "claude-haiku-5-5" and "why do orders fail" in json.dumps(sent)
    rows = store.requests(s.run_id)
    assert [r["role"] for r in rows] == ["worker"] and rows[0]["cost_usd"] is not None
    ev = s.store.events(s.run_id, "transform")[0]["data"]
    assert ev["content_class"] == "log" and ev["worker_ms"] >= 0


def test_worker_failure_falls_back_to_original(make_session, monkeypatch):
    s = make_session(modules={"m3_delegate": {"timeout_s": 2}})
    monkeypatch.setenv("PRISM_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    rt = Runtime.build(s, ALL, layer="tool")
    assert rt.on_tool_result(res("Bash", "shell", {"command": "cat logs/api.log"}, big())) is None
    assert s.store.events(s.run_id, "delegate_error")


def test_worker_backend_follows_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert Delegate().backend() == "api"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert Delegate().backend() == "claude_cli"
    assert Delegate(worker_backend="api").backend() == "api"
    with pytest.raises(ValueError):
        Delegate(worker_backend="nope").backend()


@pytest.mark.e2e
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_cli_worker_backend_through_gateway_is_logged_as_worker(make_session, store, monkeypatch):
    """Subscription mode: the worker is a one-shot `claude -p`, tagged via ANTHROPIC_CUSTOM_HEADERS."""
    mock = MockLLM(side_policy=lambda body: {"text": "L1778: ERROR pool exhausted (verbatim)"})
    ms = mock.serve()
    start_in_thread(ms)
    gw = Gateway(store, upstream=f"http://127.0.0.1:{ms.server_port}")
    gs = gw.serve(port=0)
    start_in_thread(gs)
    s = make_session(modules={"m3_delegate": {"worker_backend": "claude_cli"}},
                     task="why do orders fail")
    monkeypatch.setenv("PRISM_GATEWAY_URL", f"http://127.0.0.1:{gs.server_port}/run/{s.run_id}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-mock")  # the CLI authenticates to the mock
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    try:
        rt = Runtime.build(s, ALL, layer="tool")
        out = rt.on_tool_result(res("Bash", "shell", {"command": "cat logs/api.log"}, big()))
    finally:
        gs.shutdown()
        ms.shutdown()
    assert out is not None, s.store.events(s.run_id, "delegate_error")
    assert "pool exhausted" in out.text
    worker = [r for r in store.requests(s.run_id) if r["path"].startswith("/v1/messages")]
    assert worker and {r["role"] for r in worker} == {"worker"}
    sent = [b for b in mock.requests if "why do orders fail" in json.dumps(b)]
    assert sent and sent[-1]["model"] == "claude-haiku-5-5"
    assert "on behalf of a coding agent" in json.dumps(sent[-1].get("system"))
