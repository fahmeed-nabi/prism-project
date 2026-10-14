"""M1a — cache-stable tool disclosure (plan §4 M1a).

This module has no per-event hooks: it changes how tools are *wired*. When enabled, harness
launchers attach Prism's router MCP server (``prism.adapters.mcp_generic.router``) in place of the
downstream MCP servers, so the main model only ever sees ``prism_tool_search`` /
``prism_tool_call`` (+ an optional fixed core set) and its tool list — the first block of the
cached prefix — never changes. Long-tail schemas enter the context only as search results, which
are appended like any other tool output.

Baselines: eager loading (all downstream servers attached directly) and the harness's own
deferred tool search where it exists (Claude Code's tool search).
"""

from __future__ import annotations

from prism.core.module import PrismModule, register
from prism.core.types import Capability


@register
class ToolRouter(PrismModule):
    name = "m1a_tool_router"
    requires = frozenset({Capability.AGENT_TOOLS})
    defaults = {"top_k": 5, "core_tools": []}


def router_enabled(config_modules: dict) -> bool:
    m = config_modules.get(ToolRouter.name)
    return m is not None and m.get("enabled", True)
