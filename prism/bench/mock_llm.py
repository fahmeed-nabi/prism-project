"""An offline, Anthropic-compatible mock upstream with prompt-cache emulation.

Used for tests, adapter smoke tests and dry runs of the bench runner (no API spend).

* Responses come from a script indexed by the number of assistant turns already in the request,
  so a harness driving a multi-turn agent loop gets a deterministic trajectory.
* Cache accounting emulates Anthropic's prefix cache: the request is flattened into blocks in
  render order (tools -> system -> messages); a prefix ending at a ``cache_control`` breakpoint is
  written; later requests read the longest previously written prefix. Changing any earlier block
  (e.g. masking an old tool result) therefore shows up as lost reads and new writes, which is
  exactly what M2's byte-stability tests need to observe.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from prism.core.text import estimate_tokens

MIN_CACHEABLE = 512

Step = dict[str, Any]  # {"text": str} | {"tool_use": {"name": str, "input": dict}}


def flatten(body: dict[str, Any]) -> tuple[list[str], list[int]]:
    """Return (canonical blocks in render order, indices of blocks carrying cache_control)."""
    blocks: list[str] = []
    marks: list[int] = []

    def add(obj: Any) -> None:
        if isinstance(obj, dict) and obj.get("cache_control"):
            marks.append(len(blocks))
            obj = {k: v for k, v in obj.items() if k != "cache_control"}
        blocks.append(json.dumps(obj, sort_keys=True, ensure_ascii=False))

    for t in body.get("tools") or []:
        add(t)
    system = body.get("system")
    if isinstance(system, str):
        add({"type": "text", "text": system})
    elif isinstance(system, list):
        for b in system:
            add(b)
    for m in body.get("messages") or []:
        content = m.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for b in content or []:
            add({"role": m.get("role"), **b} if isinstance(b, dict) else b)
    if body.get("cache_control") and blocks:  # top-level automatic caching: last block
        marks.append(len(blocks) - 1)
    return blocks, sorted(set(marks))


class PromptCache:
    def __init__(self) -> None:
        self.written: set[str] = set()
        self.lock = threading.Lock()

    def account(self, body: dict[str, Any]) -> dict[str, int]:
        blocks, marks = flatten(body)
        toks = [estimate_tokens(b) for b in blocks]
        hashes, h = [], hashlib.sha1()
        for b in blocks:
            h.update(b.encode())
            hashes.append(h.copy().hexdigest())
        cum = [0]
        for t in toks:
            cum.append(cum[-1] + t)
        with self.lock:
            read_end = 0
            for i in range(len(blocks)):
                if hashes[i] in self.written:
                    read_end = i + 1
            write_end = read_end
            for mk in marks:
                if mk + 1 > read_end and cum[mk + 1] >= MIN_CACHEABLE:
                    self.written.add(hashes[mk])
                    write_end = max(write_end, mk + 1)
        total = cum[-1]
        read = cum[read_end]
        write = cum[write_end] - read
        return {"input_tokens": total - read - write, "cache_read_input_tokens": read,
                "cache_creation_input_tokens": write,
                "cache_creation": {"ephemeral_5m_input_tokens": write, "ephemeral_1h_input_tokens": 0}}


def script_policy(script: list[Step]) -> Callable[[dict[str, Any]], Step]:
    def policy(body: dict[str, Any]) -> Step:
        turn = sum(1 for m in body.get("messages", []) if m.get("role") == "assistant")
        return script[min(turn, len(script) - 1)] if script else {"text": "ok"}

    return policy


class MockLLM:
    def __init__(self, policy: Callable[[dict[str, Any]], Step] | None = None,
                 side_policy: Callable[[dict[str, Any]], Step] | None = None):
        self.policy = policy or script_policy([])
        # Harness side calls (titles, classifiers) without tools get a plain answer.
        self.side_policy = side_policy or (lambda body: {"text": "ok"})
        self.cache = PromptCache()
        self.requests: list[dict[str, Any]] = []
        self.raw_bodies: list[bytes] = []
        self._n = 0
        self.extra_headers: dict[str, str] = {}  # e.g. rate-limit headers for tests

    def respond(self, body: dict[str, Any]) -> tuple[dict[str, Any], str]:
        step = self.policy(body) if body.get("tools") else self.side_policy(body)
        self._n += 1
        if "tool_use" in step:
            tu = step["tool_use"]
            block = {"type": "tool_use", "id": f"toolu_mock{self._n:04d}", "name": tu["name"],
                     "input": tu.get("input", {})}
            stop = "tool_use"
        else:
            block = {"type": "text", "text": step.get("text", "ok")}
            stop = "end_turn"
        usage = self.cache.account(body)
        usage["output_tokens"] = estimate_tokens(json.dumps(block))
        msg = {"id": f"msg_mock{self._n:04d}", "type": "message", "role": "assistant",
               "model": body.get("model", "mock"), "content": [block], "stop_reason": stop,
               "stop_sequence": None, "usage": usage}
        return msg, stop

    def serve(self, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
        mock = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:
                self._json(200, {"data": [], "has_more": False})

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("?")[0].rstrip("/")
                if path.endswith("/count_tokens"):
                    self._json(200, {"input_tokens": estimate_tokens(raw.decode("utf-8", "replace"))})
                    return
                if not path.endswith("/v1/messages"):
                    self._json(404, {"type": "error", "error": {"type": "not_found_error",
                                                                "message": self.path}})
                    return
                body = json.loads(raw)
                mock.raw_bodies.append(raw)
                mock.requests.append(body)
                msg, _ = mock.respond(body)
                if body.get("stream"):
                    self._stream(msg)
                else:
                    self._json(200, msg)

            def _json(self, status: int, obj: Any) -> None:
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in mock.extra_headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _stream(self, msg: dict[str, Any]) -> None:
                usage = msg["usage"]
                start = {**msg, "content": [], "stop_reason": None,
                         "usage": {**usage, "output_tokens": 1}}
                events = [("message_start", {"type": "message_start", "message": start})]
                for i, block in enumerate(msg["content"]):
                    if block["type"] == "text":
                        events += [
                            ("content_block_start", {"type": "content_block_start", "index": i,
                                                     "content_block": {"type": "text", "text": ""}}),
                            ("content_block_delta", {"type": "content_block_delta", "index": i,
                                                     "delta": {"type": "text_delta",
                                                               "text": block["text"]}}),
                        ]
                    else:
                        events += [
                            ("content_block_start", {"type": "content_block_start", "index": i,
                                                     "content_block": {**block, "input": {}}}),
                            ("content_block_delta", {"type": "content_block_delta", "index": i,
                                                     "delta": {"type": "input_json_delta",
                                                               "partial_json": json.dumps(block["input"])}}),
                        ]
                    events.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
                events += [
                    ("message_delta", {"type": "message_delta",
                                       "delta": {"stop_reason": msg["stop_reason"], "stop_sequence": None},
                                       "usage": {"output_tokens": usage["output_tokens"]}}),
                    ("message_stop", {"type": "message_stop"}),
                ]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                for k, v in mock.extra_headers.items():
                    self.send_header(k, v)
                self.end_headers()
                for name, data in events:
                    payload = f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(payload), payload))
                self.wfile.write(b"0\r\n\r\n")

        from prism.gateway.proxy import QuietServer

        return QuietServer((host, port), Handler)


def start_in_thread(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return t
