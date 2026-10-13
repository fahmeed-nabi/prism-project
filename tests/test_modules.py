import copy
import json

import pytest

from prism.bench.mock_llm import PromptCache
from prism.core.expand import expand
from prism.core.runtime import Runtime
from prism.core.text import estimate_tokens
from prism.core.types import Capability, DecisionKind, ModelRequest, ToolCall, ToolResult
from prism.modules.m2_masking import LEDGER_MASK, LEDGER_POINTER
from prism.modules.m5_result_cache import cacheable

ALL = set(Capability)


def big_log(n=3000, error_at=1777):
    lines = []
    for i in range(n):
        lvl = "ERROR" if i == error_at else "INFO"
        lines.append(f"2026-10-01T12:{i // 60 % 60:02d}:{i % 60:02d}Z {lvl} svc=api req={i} "
                     f"latency_ms={i % 250} path=/v1/items/{i % 40} msg=handled request")
    lines[error_at] += " db=orders-replica-2 reason=connection pool exhausted"
    return "\n".join(lines)


def shell(cmd, cid="c1"):
    return ToolCall("Bash", {"command": cmd}, cid, "shell")


def run_result(make_session, modules, res, task=""):
    s = make_session(modules=modules, task=task)
    rt = Runtime.build(s, ALL, layer="tool")
    return s, rt.on_tool_result(res)


# -- M4 ------------------------------------------------------------------------------------

def test_m4_truncate_is_floor_without_ref(make_session):
    _, out = run_result(make_session, {"m4_offload": {"variant": "truncate"}},
                        ToolResult(shell("cat app.log"), big_log()))
    assert "lines omitted" in out.text and "prism_expand" not in out.text
    assert "ERROR" not in out.text  # the floor loses the needle: that's the point of the baseline


def test_m4_dedupe_keeps_error_line_and_ref_expands(make_session):
    log = big_log()
    s, out = run_result(make_session, {"m4_offload": {"variant": "dedupe"}},
                        ToolResult(shell("cat app.log"), log))
    assert "connection pool exhausted" in out.text
    assert estimate_tokens(out.text) < estimate_tokens(log) / 10
    ref = out.text.rsplit('ref="', 1)[1].split('"')[0]
    assert expand(s, ref) == log
    ev = s.store.events(s.run_id, "transform")[0]
    assert ev["data"]["tokens_after"] < ev["data"]["tokens_before"]


def test_m4_below_threshold_untouched(make_session):
    _, out = run_result(make_session, {"m4_offload": {"variant": "dedupe"}},
                        ToolResult(shell("ls"), "a\nb\nc"))
    assert out is None


@pytest.mark.slow
def test_m4_headroom_backend_compresses_with_ref(make_session):
    pytest.importorskip("headroom")
    log = big_log(800, error_at=500)
    _, out = run_result(make_session, {"m4_offload": {"variant": "headroom"}},
                        ToolResult(shell("cat app.log"), log))
    assert out is not None and 'prism_expand(ref="' in out.text
    assert estimate_tokens(out.text) < estimate_tokens(log)


# -- M1b -------------------------------------------------------------------------------------

def test_pdout_log_summary_errors_and_excerpts(make_session):
    _, out = run_result(make_session, {"m1b_pd_out": {}},
                        ToolResult(shell("cat app.log"), big_log()),
                        task="why are orders failing on the replica")
    assert "format: log" in out.text
    assert "L1778:" in out.text and "connection pool exhausted" in out.text
    assert "## Relevant excerpts" in out.text and 'lines="START-END"' in out.text


def test_pdout_json_shape(make_session):
    data = json.dumps([{"id": i, "name": f"n{i}", "price": i * 1.5} for i in range(2000)])
    _, out = run_result(make_session, {"m1b_pd_out": {"max_tier": 0}},
                        ToolResult(ToolCall("Read", {"file_path": "/d.json"}, "c", "read"), data))
    assert "format: JSON" in out.text
    assert "array[2000] of objects with keys ['id', 'name', 'price']" in out.text
    assert "prism_expand" not in out.text and "Relevant excerpts" not in out.text


def test_pdout_code_outline(make_session):
    code = "\n".join(f"def func_{i}(x):\n    return x + {i}\n" for i in range(600))
    _, out = run_result(make_session, {"m1b_pd_out": {"max_tier": 1}},
                        ToolResult(ToolCall("Read", {"file_path": "/m.py"}, "c", "read"), code))
    assert "outline (600 definitions)" in out.text and "L1: def func_0(x):" in out.text


# -- M2 ------------------------------------------------------------------------------------

def conversation(outputs, task="find the bug in billing"):
    """outputs: list of (tool_name, input, text). Returns an Anthropic body."""
    msgs = [{"role": "user", "content": [{"type": "text", "text": task}]}]
    for i, (name, inp, text) in enumerate(outputs):
        msgs.append({"role": "assistant", "content": [
            {"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]})
        msgs.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": text}]})
    return {"model": "mock", "max_tokens": 100, "messages": msgs,
            "cache_control": {"type": "ephemeral"}}


def filler(word, n=2000):
    return " ".join(f"{word}{i}" for i in range(n))


def window_for(outs, fill=0.8):
    """A context window that the conversation fills to `fill` (above the 75% trigger)."""
    return int(estimate_tokens(json.dumps(conversation(outs))) / fill)


def gateway_runtime(make_session, params, task=""):
    s = make_session(modules={"m2_masking": params}, task=task)
    return s, Runtime.build(s, {Capability.REQUEST_REWRITE}, layer="request")


def test_m2_below_trigger_noop(make_session):
    _, rt = gateway_runtime(make_session, {"context_window": 10**6})
    _, applied = rt.on_request(ModelRequest(conversation([("Bash", {"command": "ls"}, "x")])))
    assert applied == []


def test_m2_recency_masks_oldest_and_keeps_last_m(make_session):
    outs = [("Bash", {"command": f"cmd{i}"}, filler("w", 1000)) for i in range(8)]
    w = window_for(outs)
    s, rt = gateway_runtime(make_session, {"variant": "recency", "context_window": w,
                                           "keep_recent": 3})
    req, applied = rt.on_request(ModelRequest(conversation(outs)))
    assert applied == ["m2_masking"]
    masked = s.store.ledger_all(s.run_id, LEDGER_MASK)
    assert "t0" in masked and not {"t5", "t6", "t7"} & set(masked)
    assert estimate_tokens(json.dumps(req.body)) <= 0.5 * w
    run = s.store.events(s.run_id, "mask_run")[0]["data"]
    assert run["first_masked_msg"] == 2 and run["tokens_after_k"] > 0


def test_m2_masks_are_byte_stable_across_requests(make_session):
    outs = [("Bash", {"command": f"cmd{i}"}, filler("w", 1000)) for i in range(8)]
    _, rt = gateway_runtime(make_session, {"variant": "recency", "context_window": window_for(outs),
                                           "keep_recent": 3})
    r1, _ = rt.on_request(ModelRequest(conversation(outs)))
    # Next turn: harness resends the ORIGINAL history plus one new small result.
    r2, _ = rt.on_request(ModelRequest(conversation(outs + [("Bash", {"command": "pwd"}, "/w")])))
    n = len(r1.body["messages"])
    assert json.dumps(r2.body["messages"][:n]) == json.dumps(r1.body["messages"])


def test_m2_one_rebuild_then_cache_reads_resume(make_session):
    """Cache effect of a masking run under the prefix-cache emulator: the run costs one rebuild;
    the request after it reads the (masked) prefix again."""
    outs = [("Bash", {"command": f"cmd{i}"}, filler("w", 600)) for i in range(5)]
    # Window sized so the 3rd extra turn crosses the trigger.
    grown = outs + [("Bash", {"command": f"more{j}"}, filler("m", 600)) for j in range(3)]
    s, rt = gateway_runtime(make_session, {"variant": "recency", "keep_recent": 3,
                                           "context_window": window_for(grown, 0.76)})
    pc = PromptCache()
    reads = []
    for extra in range(6):
        body = conversation(outs + [("Bash", {"command": f"more{j}"}, filler("m", 600))
                                    for j in range(extra)])
        req, _ = rt.on_request(ModelRequest(copy.deepcopy(body)))
        reads.append(pc.account(req.body)["cache_read_input_tokens"])
    assert len(s.store.events(s.run_id, "mask_run")) == 1
    drop = next(i for i in range(1, len(reads)) if reads[i] < reads[i - 1])  # the rebuild
    assert reads[drop + 1] > reads[drop]  # reuse resumes on the masked prefix


def test_m2_relevance_prefers_superseded_and_irrelevant(make_session):
    outs = [
        ("Read", {"file_path": "/billing.py"}, "def invoice_total(): billing\n" * 600),  # t0 superseded
        ("Bash", {"command": "cat notes"}, "billing invoice totals line\n" * 600),  # t1 relevant
        ("Bash", {"command": "cat weather"}, "rain forecast cloudy day\n" * 600),  # t2 irrelevant
        ("Read", {"file_path": "/billing.py"}, "def invoice_total(): billing\n" * 600),  # t3 latest
        ("Bash", {"command": "echo hi"}, "hi"),  # t4 protected recent
    ]
    s, rt = gateway_runtime(make_session, {"variant": "relevance", "context_window": window_for(outs),
                                           "protect_recent": 1}, task="billing invoice bug")
    rt.on_request(ModelRequest(conversation(outs)))
    order = s.store.events(s.run_id, "mask_run")[0]["data"]["masked"]
    assert order[0] == "t0" and order[1] == "t2"


def test_m2_relevance_protects_working_set_and_pointer_targets(make_session):
    outs = [
        ("Read", {"file_path": "/a.py"}, filler("x", 1500)),    # t0 working set (edited later)
        ("Bash", {"command": "cat big"}, filler("y", 1500)),    # t1 pointer target
        ("Bash", {"command": "cat other"}, filler("z", 1500)),  # t2 maskable
        ("Edit", {"file_path": "/a.py", "old_string": "a", "new_string": "b"}, "ok"),
    ]
    s, rt = gateway_runtime(make_session, {"variant": "relevance", "context_window": window_for(outs),
                                           "protect_recent": 1})
    s.store.ledger_put(s.run_id, LEDGER_POINTER, "t1", "t9")
    rt.on_request(ModelRequest(conversation(outs)))
    masked = set(s.store.ledger_all(s.run_id, LEDGER_MASK))
    assert masked == {"t2"}


def test_m2_masked_content_is_recoverable(make_session):
    text = filler("needle", 2000)
    outs = [("Bash", {"command": "cat f"}, text), ("Bash", {"command": "ls"}, "a")]
    s, rt = gateway_runtime(make_session, {"variant": "recency", "context_window": window_for(outs),
                                           "keep_recent": 1})
    req, _ = rt.on_request(ModelRequest(conversation(outs)))
    ph = req.body["messages"][2]["content"][0]["content"]
    ref = ph.split('ref="')[1].split('"')[0]
    assert expand(s, ref) == text


# -- M5 ------------------------------------------------------------------------------------

def read_call(path, cid):
    return ToolCall("Read", {"file_path": str(path)}, cid, "read")


def test_m5_cacheable_rules():
    assert cacheable(shell("grep -rn foo src | head"))
    assert cacheable(shell("pytest -x tests"))
    assert not cacheable(shell("cat a > b"))
    assert not cacheable(shell("rm -rf build"))
    assert not cacheable(shell("ls && rm x"))
    assert not cacheable(ToolCall("Edit", {}, "c", "write"))


def test_m5_workspace_pointer_then_diff(make_session, tmp_path):
    f = tmp_path / "big.py"
    f.write_text("\n".join(f"line {i}" for i in range(400)))
    s = make_session(modules={"m5_result_cache": {}})
    rt = Runtime.build(s, ALL, layer="tool")
    assert rt.on_tool_result(ToolResult(read_call(f, "r1"), f.read_text())) is None
    out = rt.on_tool_result(ToolResult(read_call(f, "r2"), f.read_text()))
    assert "result unchanged" in out.text and "r1" in out.text
    assert s.store.ledger_get(s.run_id, LEDGER_POINTER, "r1") == "r2"
    f.write_text(f.read_text().replace("line 200", "line 200 CHANGED"))
    out = rt.on_tool_result(ToolResult(read_call(f, "r3"), f.read_text()))
    assert "showing only the diff" in out.text and "+line 200 CHANGED" in out.text


def test_m5_no_pointer_to_masked_output(make_session, tmp_path):
    f = tmp_path / "big.py"
    f.write_text("\n".join(f"line {i}" for i in range(400)))
    s = make_session(modules={"m5_result_cache": {}})
    rt = Runtime.build(s, ALL, layer="tool")
    rt.on_tool_result(ToolResult(read_call(f, "r1"), f.read_text()))
    s.store.ledger_put(s.run_id, LEDGER_MASK, "r1", "[masked]")
    assert rt.on_tool_result(ToolResult(read_call(f, "r2"), f.read_text())) is None


def test_m5_exact_baseline_serves_stale_output(make_session, tmp_path):
    f = tmp_path / "big.py"
    f.write_text("old\n" * 1000)
    s = make_session(modules={"m5_result_cache": {"variant": "exact"}})
    rt = Runtime.build(s, ALL, layer="tool")
    rt.on_tool_result(ToolResult(read_call(f, "r1"), f.read_text()))
    f.write_text("new\n" * 1000)
    out = rt.on_tool_result(ToolResult(read_call(f, "r2"), f.read_text()))
    assert out.text.startswith("old")  # stale: imprecise invalidation
    assert s.store.events(s.run_id, "cache_hit")[0]["data"]["mode"] == "memo_stale"


def test_m5_short_circuit_only_with_capability(make_session, tmp_path):
    s = make_session(modules={"m5_result_cache": {"short_circuit": True}})
    s.workspace = str(tmp_path)
    (tmp_path / "x.txt").write_text("x")
    rt = Runtime.build(s, ALL, layer="tool")
    out_text = filler("t", 400)
    rt.on_tool_result(ToolResult(shell("pytest -q", "p1"), out_text))
    d = rt.on_tool_call(shell("pytest -q", "p2"))
    assert d.kind == DecisionKind.SHORT_CIRCUIT and "p1" in d.result_text
    s2 = make_session(modules={"m5_result_cache": {"short_circuit": True}}, run_id="run2")
    rt2 = Runtime.build(s2, ALL - {Capability.TOOL_SHORT_CIRCUIT}, layer="tool")
    assert rt2.on_tool_call(shell("pytest -q", "p3")) is None
