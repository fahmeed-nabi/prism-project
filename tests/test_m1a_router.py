import json
import shutil
import sys

import pytest

from prism.adapters.mcp_generic.jsonrpc import StdioClient
from prism.adapters.mcp_generic.router import Router
from prism.bench.tasks.toolsuite import (
    TARGET_CUSTOMER,
    build_data,
    build_tools,
    call_tool,
    expected_answer,
)
from prism.core.text import estimate_tokens

SUITE = [{"name": "toolsuite", "command": sys.executable, "args": ["-m", "prism.bench.tasks.toolsuite"]}]


def test_toolsuite_shape_and_answer():
    tools = build_tools()
    assert len(tools) == 100 and len({t["name"] for t in tools}) == 100
    assert estimate_tokens(json.dumps(tools)) > 10_000  # the long tail is expensive to preload
    data = build_data()
    hits = call_tool("crm_list_customers", {"name_contains": "acme robotics"}, data)
    assert TARGET_CUSTOMER in {c["name"] for c in hits} and "Acme Robotics AG" in {c["name"] for c in hits}
    cid = next(c["id"] for c in hits if c["name"] == TARGET_CUSTOMER)
    inv = call_tool("billing_list_invoices", {"customer_id": cid, "status": "unpaid"}, data)
    assert round(sum(float(i["amount"]) for i in inv), 2) == expected_answer() > 0


def test_stdio_client_against_toolsuite():
    c = StdioClient(SUITE[0]["command"], SUITE[0]["args"])
    try:
        assert len(c.request("tools/list")["tools"]) == 100
        out = c.request("tools/call", {"name": "crm_get_customers", "arguments": {"id": "x"}})
        assert json.loads(out["content"][0]["text"])["id"] == "x"
    finally:
        c.close()


def test_router_search_and_call(make_session):
    s = make_session(modules={"m1a_tool_router": {}})
    r = Router(SUITE, s, top_k=3)
    try:
        assert [t["name"] for t in r.list_tools()] == ["prism_tool_search", "prism_tool_call"]
        found = json.loads(r.search("list customers filtered by name", None))
        assert found[0]["name"] == "crm_list_customers" and "name_contains" in json.dumps(found[0])
        found = json.loads(r.search("unpaid invoices for a customer", None))
        assert "billing_list_invoices" in [t["name"] for t in found]
        out = r.handle("tools/call", {"name": "prism_tool_call", "arguments": {
            "name": "crm_list_customers", "arguments": {"name_contains": "Acme Robotics GmbH"}}})
        assert TARGET_CUSTOMER in out["content"][0]["text"]
    finally:
        for c in r.clients.values():
            c.close()
    kinds = [e["kind"] for e in s.store.events(s.run_id)]
    assert {"router_ready", "tool_search", "tool_route"} <= set(kinds)


@pytest.mark.e2e
@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_mock_bench_many_tool_eager_vs_router(tmp_path):
    from prism.bench.runner import Bench

    bench = Bench(tmp_path / "out", mock=True)
    recs = bench.matrix(["many_tool"], ["C0_baseline", "C1a_router"], 1, "claude-sonnet-4-5")
    assert [r["success"] for r in recs] == [True, True], [r["check_detail"] for r in recs]
    base, routed = (r["metrics"] for r in recs)
    # Routing removes the 100 schemas from every request's prefix.
    assert routed["peak_context_tokens"] < base["peak_context_tokens"]
    ev = bench.store.events(recs[1]["run_id"])
    assert sum(e["kind"] == "tool_route" for e in ev) == 2
