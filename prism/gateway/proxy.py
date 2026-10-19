"""Layer A: the Prism gateway, an Anthropic-compatible reverse proxy.

Harnesses point their API base URL at ``http://HOST:PORT/run/<run_id>``. For each
``POST .../v1/messages`` the gateway:

1. runs request-layer modules (M2 masking, ...) configured for that run,
2. forwards to the upstream API, streaming the response back unchanged,
3. records usage (uncached input, cache writes by TTL, cache reads, output), dollar cost,
   latency and time-to-first-byte in the store.

Untouched requests are forwarded byte-for-byte. Every other path is passed through unmodified.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from prism.core.config import PrismConfig
from prism.core.runtime import Runtime
from prism.core.session import Session
from prism.core.store import Store
from prism.core.text import estimate_tokens
from prism.core.types import Capability, ModelRequest
from prism.gateway.pricing import cost_usd
from prism.gateway.usage import SSEUsageParser, parse_json_response

log = logging.getLogger("prism.gateway")

GATEWAY_CAPABILITIES = frozenset({Capability.REQUEST_REWRITE, Capability.TELEMETRY})
_RUN_PATH = re.compile(r"^/run/([A-Za-z0-9_.\-]+)(/.*)$")
ROLE_HEADER = "x-prism-role"  # "worker" for Prism's own delegated calls (M3); stripped upstream
_HOP_HEADERS = {"host", "content-length", "connection", "accept-encoding", "transfer-encoding",
                "keep-alive", "proxy-connection", "te", "upgrade", ROLE_HEADER}
_SCALE_EMA = 0.5
RATELIMIT_PREFIXES = ("anthropic-ratelimit-", "retry-after")


class QuietServer(ThreadingHTTPServer):
    """Threading server that ignores clients dropping keep-alive connections."""

    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        super().handle_error(request, client_address)


class Gateway:
    def __init__(self, store: Store, config: PrismConfig | None = None,
                 upstream: str = "https://api.anthropic.com", timeout: float = 600.0):
        self.store = store
        self.default_config = config or PrismConfig(db=store.path)
        self.upstream = urlsplit(upstream)
        self.timeout = timeout
        self._runtimes: dict[str, Runtime] = {}
        self._scale: dict[str, float] = {}
        self._lock = threading.Lock()

    # -- per-run state ----------------------------------------------------------------------
    def runtime(self, run_id: str) -> Runtime:
        with self._lock:
            rt = self._runtimes.get(run_id)
            if rt is None:
                info = self.store.run_info(run_id)
                cfg = PrismConfig.from_dict(info["config"]) if info and info["config"] else self.default_config
                harness = ((info or {}).get("meta") or {}).get("harness") or "gateway"
                session = Session(run_id=run_id, store=self.store, config=cfg, harness=harness)
                rt = Runtime.build(session, GATEWAY_CAPABILITIES, layer="request")
                self._runtimes[run_id] = rt
            return rt

    def token_scale(self, run_id: str) -> float:
        return self._scale.get(run_id, 1.0)

    def _update_scale(self, run_id: str, est: int, actual: int) -> None:
        if est <= 0 or actual <= 0:
            return
        ratio = actual / est
        old = self._scale.get(run_id)
        self._scale[run_id] = ratio if old is None else _SCALE_EMA * ratio + (1 - _SCALE_EMA) * old

    # -- request transform ------------------------------------------------------------------
    def transform(self, run_id: str, raw: bytes) -> tuple[bytes, dict[str, Any] | None, list[str]]:
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return raw, None, []
        rt = self.runtime(run_id)
        if not rt.modules:
            return raw, body, []
        req = ModelRequest(body=body, meta={"token_scale": self.token_scale(run_id)})
        req, applied = rt.on_request(req)
        if not applied:
            return raw, body, []
        out = json.dumps(req.body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return out, req.body, applied

    def serve(self, host: str = "127.0.0.1", port: int = 8787) -> ThreadingHTTPServer:
        gateway = self

        class Handler(_Handler):
            gw = gateway

        return QuietServer((host, port), Handler)


class _Handler(BaseHTTPRequestHandler):
    gw: Gateway
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # route to logging, not stderr
        log.debug(fmt, *args)

    def _split_run(self) -> tuple[str, str]:
        m = _RUN_PATH.match(self.path)
        return (m.group(1), m.group(2)) if m else ("default", self.path)

    def do_GET(self) -> None:
        if self.path.rstrip("/") == "/prism/health":
            self._send_json(200, {"ok": True})
            return
        run_id, path = self._split_run()
        self._forward(run_id, path, b"", telemetry=False)

    def do_POST(self) -> None:
        run_id, path = self._split_run()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        is_messages = path.split("?")[0].rstrip("/") == "/v1/messages"
        self._forward(run_id, path, raw, telemetry=is_messages)

    def _send_json(self, status: int, obj: Any) -> None:
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _forward(self, run_id: str, path: str, raw: bytes, telemetry: bool) -> None:
        gw = self.gw
        body_obj, applied = None, []
        if telemetry and self.headers.get(ROLE_HEADER, "main") == "main":
            try:
                raw, body_obj, applied = gw.transform(run_id, raw)
            except Exception as e:  # a module bug must not take the agent down
                log.exception("request transform failed")
                gw.store.log_event(run_id, "gateway_error", "", stage="transform", error=repr(e))
        up = gw.upstream
        conn_cls = http.client.HTTPSConnection if up.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(up.hostname, up.port, timeout=gw.timeout)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP_HEADERS}
        headers["Accept-Encoding"] = "identity"
        if raw:
            headers["Content-Length"] = str(len(raw))
        t0 = time.monotonic()
        try:
            conn.request(self.command, up.path.rstrip("/") + path, body=raw or None, headers=headers)
            resp = conn.getresponse()
        except OSError as e:
            gw.store.log_event(run_id, "gateway_error", "", stage="upstream", error=repr(e))
            self._send_json(502, {"type": "error", "error": {"type": "api_error",
                                                             "message": f"prism gateway: {e}"}})
            return
        streaming = "text/event-stream" in (resp.getheader("Content-Type") or "")
        if telemetry:
            limits = {k.lower(): v for k, v in resp.getheaders()
                      if k.lower().startswith(RATELIMIT_PREFIXES)}
            if limits:  # the runner reads these to wait out a usage limit (and to pace runs)
                gw.store.log_event(run_id, "ratelimit", "", status=resp.status, headers=limits)
        self.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() not in _HOP_HEADERS and k.lower() != "content-encoding":
                self.send_header(k, v)
        parser = SSEUsageParser() if streaming else None
        ttft = None
        # Telemetry is recorded before the response is finalized, so a client that has seen the
        # end of a response can rely on its usage row existing.
        if streaming:
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            body_bytes = b""
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if ttft is None:
                    ttft = (time.monotonic() - t0) * 1000
                parser.feed(chunk)
                try:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                except OSError:
                    break
            conn.close()
            if telemetry:
                self._record(run_id, path, raw, body_obj, applied, resp.status, parser, b"",
                             (time.monotonic() - t0) * 1000, ttft)
            try:
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass
        else:
            body_bytes = resp.read()
            conn.close()
            ttft = (time.monotonic() - t0) * 1000
            if telemetry:
                self._record(run_id, path, raw, body_obj, applied, resp.status, None, body_bytes,
                             ttft, ttft)
            self.send_header("Content-Length", str(len(body_bytes)))
            self.end_headers()
            self.wfile.write(body_bytes)

    def _record(self, run_id: str, path: str, raw: bytes, body_obj: dict[str, Any] | None,
                applied: list[str], status: int, parser: SSEUsageParser | None,
                body_bytes: bytes, latency: float, ttft: float | None) -> None:
        gw = self.gw
        if parser is not None:
            usage, stop, model = parser.usage(), parser.stop_reason, parser.model
        else:
            usage, stop, _ = parse_json_response(body_bytes)
            model = None
        if body_obj is None and raw:
            try:
                body_obj = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                body_obj = {}
        model = model or (body_obj or {}).get("model", "")
        est_in = estimate_tokens(raw.decode("utf-8", "replace")) if raw else 0
        if status == 200 and self.headers.get(ROLE_HEADER, "main") == "main":
            gw._update_scale(run_id, est_in, usage.total_input)
        gw.store.log_request(
            run_id, role=self.headers.get(ROLE_HEADER, "main"), model=model, path=path,
            status=status, latency_ms=latency,
            ttft_ms=ttft, input_tokens=usage.input_tokens, cache_write_5m=usage.cache_write_5m,
            cache_write_1h=usage.cache_write_1h, cache_read=usage.cache_read,
            output_tokens=usage.output_tokens, cost_usd=cost_usd(model, usage),
            est_tokens_in=est_in, est_tokens_out=None, stop_reason=stop, modules=applied)


def run_gateway(host: str, port: int, store: Store, config: PrismConfig | None,
                upstream: str) -> None:
    gw = Gateway(store, config, upstream)
    server = gw.serve(host, port)
    print(f"prism gateway on http://{host}:{port}/run/<run_id> -> {upstream}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
