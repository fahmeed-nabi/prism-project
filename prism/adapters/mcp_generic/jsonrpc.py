"""Minimal MCP plumbing over stdio (newline-delimited JSON-RPC 2.0): a server loop and a client."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Any

PROTOCOL = "2025-06-18"

Handler = Callable[[str, dict[str, Any]], Any]  # (method, params) -> result; raise for errors


class RPCError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def serve_stdio(handler: Handler, server_info: dict[str, str],
                on_error: Callable[[Exception], None] | None = None) -> None:
    """Answer ``initialize``/``ping`` itself and delegate every other request to ``handler``."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        mid, method = msg.get("id"), msg.get("method", "")
        if mid is None:
            continue  # notification
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                result: Any = {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                               "capabilities": {"tools": {}}, "serverInfo": server_info}
            elif method == "ping":
                result = {}
            else:
                result = handler(method, params)
            reply = {"jsonrpc": "2.0", "id": mid, "result": result}
        except RPCError as e:
            reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": e.code, "message": str(e)}}
        except Exception as e:  # noqa: BLE001 - report as a JSON-RPC error, keep serving
            if on_error:
                on_error(e)
            reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": repr(e)}}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


class StdioClient:
    """Spawn an MCP server and talk to it synchronously (one request at a time)."""

    def __init__(self, command: str, args: list[str], env: dict[str, str] | None = None,
                 cwd: str | None = None):
        self.proc = subprocess.Popen([command, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, cwd=cwd, text=True,
                                     encoding="utf-8", bufsize=1)
        self._id = 0
        self._lock = threading.Lock()
        self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "prism-router", "version": "0.1.0"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        with self._lock:
            self._id += 1
            mid = self._id
            self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
            assert self.proc.stdout is not None
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    raise RPCError(-32000, f"server exited during {method}")
                msg = json.loads(line)
                if msg.get("id") != mid:
                    continue  # notifications / stray messages
                if "error" in msg:
                    raise RPCError(msg["error"].get("code", -32000), msg["error"].get("message", ""))
                return msg.get("result")

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
