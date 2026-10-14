"""M1a's agent-facing half: a cache-stable tool router (CacheRouter pattern, plan §4 M1a).

The harness attaches this one MCP server instead of the downstream servers. Its tool list never
changes — ``prism_tool_search`` and ``prism_tool_call`` (plus an optional fixed core set) — so the
main model's cached prefix is stable no matter which long-tail tool a turn needs. Downstream
servers come from $PRISM_ROUTER_SERVERS (JSON list of {name, command, args}).
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from prism.adapters.mcp_generic.jsonrpc import RPCError, StdioClient, serve_stdio
from prism.core.session import Session
from prism.core.text import BM25, estimate_tokens

SEARCH = {
    "name": "prism_tool_search",
    "description": ("Search the catalog of additional tools available through Prism (business "
                    "systems, integrations, data sources). Returns the best-matching tools with "
                    "their descriptions and input schemas; call one with prism_tool_call."),
    "inputSchema": {"type": "object", "properties": {
        "query": {"type": "string", "description": "What you want to do, in plain words"},
        "k": {"type": "integer", "description": "Number of results (default 5)"}},
        "required": ["query"]},
}
CALL = {
    "name": "prism_tool_call",
    "description": "Invoke a tool found with prism_tool_search, by exact name, with its arguments.",
    "inputSchema": {"type": "object", "properties": {
        "name": {"type": "string", "description": "Exact tool name from prism_tool_search"},
        "arguments": {"type": "object", "description": "Arguments matching the tool's input schema"}},
        "required": ["name"]},
}


class Router:
    def __init__(self, servers: list[dict[str, Any]], session: Session, top_k: int = 5,
                 core_tools: list[str] | None = None):
        self.session = session
        self.top_k = top_k
        self.clients: dict[str, StdioClient] = {}
        self.catalog: dict[str, tuple[str, dict[str, Any]]] = {}
        for srv in servers:
            client = StdioClient(srv["command"], list(srv.get("args", [])), env=os.environ.copy())
            self.clients[srv["name"]] = client
            for tool in client.request("tools/list").get("tools", []):
                self.catalog.setdefault(tool["name"], (srv["name"], tool))
        self.names = list(self.catalog)
        docs = [f"{n} {n.replace('_', ' ')} {t['description']} "
                + " ".join(t.get("inputSchema", {}).get("properties", {}))
                for n, (_, t) in self.catalog.items()]
        self.index = BM25(docs)
        self.core = [self.catalog[n][1] for n in (core_tools or []) if n in self.catalog]
        session.log("router_ready", "m1a_tool_router", tools=len(self.catalog),
                    catalog_tokens=estimate_tokens(json.dumps([t for _, t in self.catalog.values()])))

    def list_tools(self) -> list[dict[str, Any]]:
        return [SEARCH, CALL, *self.core]

    def search(self, query: str, k: int | None) -> str:
        idx = self.index.top(query, k or self.top_k)
        hits = [self.catalog[self.names[i]][1] for i in idx]
        text = json.dumps([{"name": t["name"], "description": t["description"],
                            "input_schema": t.get("inputSchema", {})} for t in hits], indent=1)
        self.session.log("tool_search", "m1a_tool_router", query=query,
                         results=[t["name"] for t in hits], tokens=estimate_tokens(text))
        return text if hits else "[] (no matching tools; try different words)"

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in self.catalog:
            raise RPCError(-32602, f"unknown tool {name}; use prism_tool_search first")
        server, _ = self.catalog[name]
        self.session.log("tool_route", "m1a_tool_router", tool=name, server=server)
        return self.clients[server].request("tools/call", {"name": name, "arguments": arguments})

    def handle(self, method: str, params: dict[str, Any]) -> Any:
        if method == "tools/list":
            return {"tools": self.list_tools()}
        if method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            if name == "prism_tool_search":
                return {"content": [{"type": "text", "text": self.search(str(args.get("query", "")),
                                                                         args.get("k"))}]}
            if name == "prism_tool_call":
                return self.call(str(args.get("name", "")), args.get("arguments") or {})
            if any(t["name"] == name for t in self.core):
                return self.call(str(name), args)
            raise RPCError(-32602, f"unknown tool {name}")
        raise RPCError(-32601, f"method not found: {method}")


def main() -> int:
    session = Session.from_env(harness="mcp_router")
    params = session.config.modules.get("m1a_tool_router", {})
    servers = json.loads(os.environ.get("PRISM_ROUTER_SERVERS", "[]"))
    router = Router(servers, session, int(params.get("top_k", 5)), params.get("core_tools", []))

    def on_error(e: Exception) -> None:
        session.log("adapter_error", "", adapter="mcp_router", error=repr(e))

    try:
        serve_stdio(router.handle, {"name": "prism_router", "version": "0.1.0"}, on_error)
    finally:
        for c in router.clients.values():
            c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
