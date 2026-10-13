import pytest

from prism.core.expand import expand
from prism.core.module import REGISTRY, PrismModule, register
from prism.core.runtime import Runtime
from prism.core.store import make_ref
from prism.core.text import BM25, chunk_lines, terms
from prism.core.types import Capability, Decision, ToolCall, ToolResult
from prism.core.workspace import file_digest, tree_digest


def test_terms_split_identifiers():
    assert {"parse_config", "parse", "config", "loadfile", "load", "file"} <= set(
        terms("parse_config loadFile")
    )


def test_bm25_ranks_matching_chunk_first():
    docs = ["alpha beta", "the database connection timed out", "gamma delta"]
    assert BM25(docs).top("database timeout connection", 2)[0] == 1


def test_chunk_lines_numbering():
    chunks = chunk_lines("\n".join(str(i) for i in range(1, 101)), 40)
    assert [(a, b) for a, b, _ in chunks] == [(1, 40), (41, 80), (81, 100)]


def test_make_ref_is_deterministic():
    assert make_ref("a", "b") == make_ref("a", "b") != make_ref("a", "c")


def test_store_ledger_is_append_only(store):
    store.ledger_put("r", "ns", "k", "first")
    store.ledger_put("r", "ns", "k", "second")  # ignored: entries are permanent
    store.ledger_put("r", "ns", "k2", "x")
    assert store.ledger_all("r", "ns") == {"k": "first", "k2": "x"}


def test_expand_full_lines_query(make_session):
    s = make_session()
    content = "\n".join(f"line {i} filler" for i in range(1, 200)) + "\nline 200 database exploded"
    s.store.put_artifact("ref_x", s.run_id, "m4_offload", "shell:cat log", content)
    assert expand(s, "ref_x") == content
    assert expand(s, "ref_x", lines="2-3") == "2: line 2 filler\n3: line 3 filler"
    assert "database exploded" in expand(s, "ref_x", query="database")
    assert "unknown ref" in expand(s, "ref_missing")
    ev = s.store.events(s.run_id, "expand")
    assert [e["data"]["mode"] for e in ev] == ["full", "lines", "query"]
    assert all(e["module"] == "m4_offload" for e in ev)


def test_workspace_digests_change_on_write(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("one")
    d1, t1 = file_digest(f), tree_digest(tmp_path)
    f.write_text("two!")
    assert file_digest(f) != d1 and tree_digest(tmp_path) != t1
    assert file_digest(tmp_path / "nope") == "missing"


@register
class _NeedsShortCircuit(PrismModule):
    name = "_test_short_circuit"
    requires = frozenset({Capability.TOOL_SHORT_CIRCUIT})

    def on_tool_call(self, call, s):
        return Decision.short_circuit("cached")


@register
class _Upper(PrismModule):
    name = "_test_upper"
    requires = frozenset({Capability.TOOL_OUTPUT_REWRITE})
    defaults = {"suffix": "!"}

    def on_tool_result(self, res, s):
        return ToolResult(res.call, res.text.upper() + self.suffix)


def test_runtime_refuses_modules_missing_capabilities(make_session):
    s = make_session(modules={"_test_short_circuit": {}, "_test_upper": {"suffix": "?"}})
    rt = Runtime.build(s, {Capability.TOOL_OUTPUT_REWRITE})
    assert [m.name for m in rt.modules] == ["_test_upper"]
    assert rt.unavailable[0].module == "_test_short_circuit"
    assert rt.unavailable[0].missing == ["tool_short_circuit"]
    rt.report_unavailable()
    assert s.store.events(s.run_id, "module_unavailable")[0]["module"] == "_test_short_circuit"
    out = rt.on_tool_result(ToolResult(ToolCall("Bash", {}, "c1", "shell"), "hi"))
    assert out.text == "HI?"


def test_runtime_rejects_unknown_params_and_modules(make_session):
    with pytest.raises(ValueError):
        Runtime.build(make_session(modules={"_test_upper": {"bogus": 1}}), set(Capability))
    with pytest.raises(KeyError):
        Runtime.build(make_session(modules={"no_such_module": {}}), set(Capability))


def test_runtime_skips_prism_tools_and_logs_rereads(make_session):
    s = make_session(modules={"_test_upper": {}})
    rt = Runtime.build(s, set(Capability))
    assert rt.on_tool_result(ToolResult(ToolCall("mcp__prism__prism_expand", {}, "c"), "x")) is None
    s.store.put_artifact("ref_1", s.run_id, "m4_offload", "read:/a.py", "content")
    rt.on_tool_call(ToolCall("Read", {"file_path": "/a.py"}, "c2", "read"))
    assert s.store.events(s.run_id, "reread")[0]["data"]["refs"] == ["ref_1"]


def test_registry_contains_test_modules():
    assert "_test_upper" in REGISTRY
