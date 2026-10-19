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
        NativeFeature("large-output offload (>30K chars persisted, ~2KB preview)", "m4_offload", ""),
        NativeFeature("failed-command output truncation", "m1b_pd_out", ""),
        NativeFeature("subagents (Task tool: a fresh context on the same model)", "m3_delegate",
                      "--disallowedTools Task"),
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

# What a module does when the harness already has an overlapping native feature (plan §5.5).
#   combine   run both; the native feature is part of the baseline and the run reports the pair
#   defer     keep the native feature, do not load the module
#   override  turn the native feature off (when the harness allows it) and run the module
NATIVE_POLICIES = ("combine", "defer", "override")


def native_overlaps(harness: str, module: str) -> list[NativeFeature]:
    prof = PROFILES.get(harness)
    return [f for f in prof.native if f.overlaps == module] if prof else []


def native_policy(params: dict) -> str:
    policy = params.get("native", "combine")
    if policy not in NATIVE_POLICIES:
        raise ValueError(f"native policy must be one of {NATIVE_POLICIES}, got {policy!r}")
    return policy


def native_overrides(modules: dict[str, dict], harness: str) -> tuple[dict[str, str], list[str]]:
    """Environment that turns off the native features overridden by ``modules``, plus the
    features that cannot be turned off this way (those runs report the combination)."""
    env: dict[str, str] = {}
    manual: list[str] = []
    for name, params in modules.items():
        if not params.get("enabled", True) or native_policy(params) != "override":
            continue
        for f in native_overlaps(harness, name):
            key, sep, value = f.disable.partition("=")
            if sep and key.isupper():
                env[key] = value
            else:
                manual.append(f"{name}: {f.name}" + (f" ({f.disable})" if f.disable else ""))
    return env, manual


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
