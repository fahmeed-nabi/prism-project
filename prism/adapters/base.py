"""Adapter profiles: what each harness integration can do, and which native features overlap
with Prism modules (plan §5.2, §5.5).

An adapter is the only harness-specific code. It translates native tool events into
``ToolCall``/``ToolResult`` and back; the gateway covers the request layer for any harness with a
configurable API base URL.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from prism.core.types import Capability as C


@dataclass(frozen=True)
class NativeFeature:
    name: str
    overlaps: str  # Prism module it overlaps with
    disable: str  # how to turn it off for an `override` run ("" = cannot)


@dataclass(frozen=True)
class AdapterProfile:
    name: str
    capabilities: frozenset[C]
    native: tuple[NativeFeature, ...] = ()
    fidelity: dict[str, str] = field(default_factory=dict)  # caveats per capability


CLAUDE_CODE = AdapterProfile(
    name="claude_code",
    capabilities=frozenset({C.REQUEST_REWRITE, C.TELEMETRY, C.TOOL_OUTPUT_REWRITE,
                            C.TOOL_INPUT_REWRITE, C.TOOL_SHORT_CIRCUIT, C.AGENT_TOOLS}),
    native=(
        NativeFeature("auto-compaction", "m2_masking", "DISABLE_AUTO_COMPACT=1"),
        NativeFeature("tool search (deferred MCP schemas)", "m1a_tool_router", "ENABLE_TOOL_SEARCH=false"),
    ),
    fidelity={
        C.TOOL_SHORT_CIRCUIT.value: "PreToolUse deny + reason: the model sees the answer as a tool error",
        C.TOOL_OUTPUT_REWRITE.value: "PostToolUse updatedToolOutput must match the built-in tool's "
                                     "output schema; Glob (file lists) is passed through",
        C.REQUEST_REWRITE.value: "via the gateway (ANTHROPIC_BASE_URL)",
        C.AGENT_TOOLS.value: "via the Prism MCP server (mcp__prism__prism_expand)",
    },
)

PI = AdapterProfile(
    name="pi",
    capabilities=frozenset({C.REQUEST_REWRITE, C.TELEMETRY, C.TOOL_OUTPUT_REWRITE,
                            C.TOOL_INPUT_REWRITE, C.TOOL_SHORT_CIRCUIT, C.AGENT_TOOLS}),
    native=(
        NativeFeature("compaction", "m2_masking", "settings compaction.enabled=false"),
        NativeFeature("built-in tool truncation (50KB / 2000 lines, full output to a temp file)",
                      "m4_offload", ""),
    ),
    fidelity={
        C.TOOL_SHORT_CIRCUIT.value: "tool_call handler returns {block, reason}",
        C.TOOL_OUTPUT_REWRITE.value: "tool_result handler returns a content patch; fires for failed "
                                     "calls too (isError), so no exit-code wrapper is needed",
        C.REQUEST_REWRITE.value: "via the gateway (provider baseUrl) or the `context` event",
        C.AGENT_TOOLS.value: "pi.registerTool (Pi has no MCP)",
    },
)

PROXY_ONLY = AdapterProfile(
    name="proxy_only",
    capabilities=frozenset({C.REQUEST_REWRITE, C.TELEMETRY}),
    fidelity={C.REQUEST_REWRITE.value: "via the gateway only; no tool events"},
)

PROFILES = {p.name: p for p in (CLAUDE_CODE, PI, PROXY_ONLY)}


def capability_matrix(module_names: list[str]) -> dict[str, dict[str, list[str]]]:
    """For each profile, which modules load and which are refused (with missing capabilities)."""
    from prism.core.module import REGISTRY
    from prism.core.runtime import load_builtin_modules

    load_builtin_modules()
    out: dict[str, dict[str, list[str]]] = {}
    for prof in PROFILES.values():
        row: dict[str, list[str]] = {}
        for name in module_names:
            missing = sorted(c.value for c in REGISTRY[name].requires - prof.capabilities)
            row[name] = missing
        out[prof.name] = row
    return out
