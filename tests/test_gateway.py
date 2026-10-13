import http.client
import json

import pytest

from prism.bench.mock_llm import MockLLM, PromptCache, start_in_thread
from prism.core.config import PrismConfig
from prism.core.module import PrismModule, register
from prism.core.types import Capability
from prism.gateway.pricing import Usage, cost_usd, price_for
from prism.gateway.proxy import Gateway
from prism.gateway.usage import SSEUsageParser


def test_price_lookup_prefix_and_suffix():
    assert price_for("claude-opus-5-5").cache_read == 0.20
    assert price_for("claude-opus-5").input == 5.0  # not confused with opus-5-5
    assert price_for("claude-sonnet-4-5-20250929").input == 3.0
    assert price_for("claude-opus-4-8[1m]").input == 5.0
    assert price_for("gpt-5") is None


def test_cost_counts_every_usage_category():
    u = Usage(input_tokens=1_000_000, cache_write_5m=1_000_000, cache_write_1h=1_000_000,
              cache_read=1_000_000, output_tokens=1_000_000)
    # opus-5-5: 4 + 5 + 8 + 0.2 + 20
    assert cost_usd("claude-opus-5-5", u) == pytest.approx(37.2)


def test_haiku_tiered_pricing():
    small, big = Usage(input_tokens=50_000), Usage(input_tokens=150_000)
    assert cost_usd("claude-haiku-5-5", small) == pytest.approx(50_000 * 0.10 / 1e6)
    assert cost_usd("claude-haiku-5-5", big) == pytest.approx(150_000 * 0.50 / 1e6)


def test_usage_ttl_split_defaults_to_5m():
    u = Usage.from_api({"input_tokens": 3, "cache_creation_input_tokens": 10, "output_tokens": 2})
    assert (u.cache_write_5m, u.cache_write_1h) == (10, 0)
    u = Usage.from_api({"cache_creation_input_tokens": 10,
                        "cache_creation": {"ephemeral_5m_input_tokens": 4,
                                           "ephemeral_1h_input_tokens": 6}})
    assert (u.cache_write_5m, u.cache_write_1h) == (4, 6)


def test_sse_parser_handles_split_chunks():
    stream = (b'event: message_start\ndata: {"type":"message_start","message":{"model":"m",'
              b'"usage":{"input_tokens":5,"cache_read_input_tokens":7,"output_tokens":1}}}\n\n'
              b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":'
              b'"end_turn"},"usage":{"output_tokens":42}}\n\n')
    p = SSEUsageParser()
    for i in range(0, len(stream), 7):
        p.feed(stream[i : i + 7])
    u = p.usage()
    assert (u.input_tokens, u.cache_read, u.output_tokens) == (5, 7, 42)
    assert p.stop_reason == "end_turn" and p.model == "m"


def _body(n_turns, cache=True, big=4000):
    """An append-only conversation, as an agent loop produces: body(n) extends body(n-1)."""
    msgs = []
    for i in range(n_turns):
        msgs.append({"role": "user", "content": [{"type": "text", "text": f"q{i} " + "x" * big}]})
        if i < n_turns - 1:
            msgs.append({"role": "assistant", "content": [{"type": "text", "text": f"a{i}"}]})
    body = {"model": "mock", "max_tokens": 100, "messages": msgs}
    if cache:
        body["cache_control"] = {"type": "ephemeral"}
    return body


def test_mock_prompt_cache_reads_growing_prefix_and_misses_on_edit():
    pc = PromptCache()
    first = pc.account(_body(2))
    assert first["cache_read_input_tokens"] == 0 and first["cache_creation_input_tokens"] > 0
    second = pc.account(_body(3))
    assert second["cache_read_input_tokens"] > 0
    edited = _body(3)
    edited["messages"][0]["content"][0]["text"] = "changed"
    third = pc.account(edited)
    assert third["cache_read_input_tokens"] == 0  # earliest block changed -> nothing reusable


@pytest.fixture
def stack(store):
    mock = MockLLM()
    ms = mock.serve()
    start_in_thread(ms)
    gw = Gateway(store, PrismConfig(db=store.path), upstream=f"http://127.0.0.1:{ms.server_port}")
    gs = gw.serve(port=0)
    start_in_thread(gs)
    yield mock, gw, gs.server_port
    gs.shutdown()
    ms.shutdown()


def _post(port, path, body):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    raw = json.dumps(body).encode()
    c.request("POST", path, body=raw, headers={"Content-Type": "application/json",
                                               "x-api-key": "test"})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, r.getheader("Content-Type"), data, raw


def test_gateway_passthrough_is_byte_identical_and_logs_usage(stack, store):
    mock, _gw, port = stack
    status, _, data, raw = _post(port, "/run/r1/v1/messages", _body(1))
    assert status == 200 and json.loads(data)["type"] == "message"
    assert mock.raw_bodies[-1] == raw
    rows = store.requests("r1")
    assert len(rows) == 1
    assert rows[0]["status"] == 200 and rows[0]["cost_usd"] > 0
    assert rows[0]["cache_write_5m"] > 0 and rows[0]["output_tokens"] > 0


def test_gateway_streaming_relays_sse_and_parses_usage(stack, store):
    _mock, _gw, port = stack
    _post(port, "/run/r2/v1/messages", _body(1))
    status, ctype, data, _ = _post(port, "/run/r2/v1/messages", {**_body(2), "stream": True})
    assert status == 200 and "text/event-stream" in ctype
    assert b"message_stop" in data
    rows = store.requests("r2")
    assert rows[1]["cache_read"] > 0 and rows[1]["stop_reason"] == "end_turn"
    assert rows[1]["ttft_ms"] is not None


def test_gateway_passes_other_paths_without_logging(stack, store):
    _, _, port = stack
    status, _, data, _ = _post(port, "/run/r3/v1/messages/count_tokens", _body(1))
    assert status == 200 and "input_tokens" in json.loads(data)
    assert store.requests("r3") == []


@register
class _TagSystem(PrismModule):
    name = "_test_tag_system"
    requires = frozenset({Capability.REQUEST_REWRITE})

    def on_request(self, req, s):
        req.body["system"] = "tagged"
        return req


def test_gateway_applies_per_run_config(stack, store):
    mock, _gw, port = stack
    store.register_run("r4", config={"modules": {"_test_tag_system": {}}})
    _post(port, "/run/r4/v1/messages", _body(1))
    assert mock.requests[-1]["system"] == "tagged"
    assert json.loads(store.requests("r4")[0]["modules"]) == ["_test_tag_system"]
    _post(port, "/run/other/v1/messages", _body(1))
    assert "system" not in mock.requests[-1]


def test_gateway_returns_502_when_upstream_down(store):
    gw = Gateway(store, upstream="http://127.0.0.1:9")
    gs = gw.serve(port=0)
    start_in_thread(gs)
    status, _, data, _ = _post(gs.server_port, "/run/r5/v1/messages", _body(1))
    gs.shutdown()
    assert status == 502 and json.loads(data)["type"] == "error"
    assert store.events("r5", "gateway_error")
