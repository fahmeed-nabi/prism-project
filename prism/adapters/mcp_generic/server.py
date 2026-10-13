"""A minimal stdio MCP server exposing Prism's agent-facing tools (currently ``prism_expand``).

Any MCP-capable harness can attach it; in Claude Code the tool appears as
``mcp__prism__prism_expand``. Dependency-free: newline-delimited JSON-RPC 2.0 over stdio.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from prism.core.expand import EXPAND_INPUT_SCHEMA, EXPAND_TOOL_DESCRIPTION, expand
from prism.core.session import Session

SERVER_INFO = {"name": "prism", "version": "0.1.0"}
DEFAULT_PROTOCOL = "2025-06-18"

TOOLS = [{"name": "prism_expand", "description": EXPAND_TOOL_DESCRIPTION,
          "inputSchema": EXPAND_INPUT_SCHEMA}]


def handle(msg: dict[str, Any], session: Session) -> dict[str, Any] | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # notification
        return None
    params = msg.get("params") or {}
    if method == "initialize":
        result: Any = {"protocolVersion": params.get("protocolVersion", DEFAULT_PROTOCOL),
                       "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name != "prism_expand":
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602, "message": f"unknown tool {name}"}}
        text = expand(session, str(args.get("ref", "")), args.get("lines"), args.get("query"))
        result = {"content": [{"type": "text", "text": text}], "isError": text.startswith("[prism] unknown")}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> int:
    session = Session.from_env(harness="mcp")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            reply = handle(msg, session)
        except Exception as e:  # noqa: BLE001 - report as a JSON-RPC error, keep serving
            session.log("adapter_error", "", adapter="mcp", error=repr(e))
            reply = {"jsonrpc": "2.0", "id": msg.get("id"),
                     "error": {"code": -32603, "message": repr(e)}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
