"""Harness-independent data types shared by modules, adapters, the gateway and the planner.

Adapters translate their harness's native events into these types; modules only ever see these.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any


class Capability(str, enum.Enum):
    """What an adapter can do on behalf of a module (plan §5.2)."""

    REQUEST_REWRITE = "request_rewrite"  # rewrite the full model request (gateway / Pi `context`)
    TOOL_OUTPUT_REWRITE = "tool_output_rewrite"  # replace a tool's result before the model sees it
    TOOL_INPUT_REWRITE = "tool_input_rewrite"  # rewrite a tool's arguments before it runs
    TOOL_SHORT_CIRCUIT = "tool_short_circuit"  # skip execution and answer from Prism
    AGENT_TOOLS = "agent_tools"  # expose extra tools (prism_expand, ...) via MCP or native registration
    TELEMETRY = "telemetry"  # observe usage/cache fields of every model call


_KINDS = {
    "bash": "shell", "shell": "shell",
    "read": "read", "view": "read",
    "grep": "search", "glob": "search", "find": "search", "ls": "search",
    "edit": "write", "write": "write", "multiedit": "write", "notebookedit": "write",
}


def classify_tool(name: str) -> str:
    """Normalize harness tool names (Claude Code "Bash", Pi "bash", MCP "mcp__srv__tool")."""
    if name.startswith("mcp__"):
        return "mcp"
    return _KINDS.get(name.lower(), "other")


@dataclass
class ToolCall:
    """A tool invocation the agent is about to make."""

    tool: str  # harness-native tool name ("Bash", "Read", "mcp__x__y", "bash", "read")
    args: dict[str, Any]
    call_id: str = ""
    kind: str = ""  # normalized kind: "shell" | "read" | "search" | "write" | "mcp" | "other"

    def target(self, limit: int = 300) -> str:
        """What the call acts on (command, path or pattern, plus a read's line window), for
        telemetry: re-reads of the same target become measurable, and the demo shows it."""
        a = self.args
        t = str(a.get("command") or a.get("file_path") or a.get("path") or a.get("pattern")
                or a.get("query") or a.get("description") or "").replace("\n", " ")
        if a.get("offset") or a.get("limit"):
            t += f" [lines {a.get('offset') or 1}+{a.get('limit') or ''}]"
        return t if len(t) <= limit else t[: limit - 3] + "..."


@dataclass
class ToolResult:
    """A tool's output, normalized to text.

    ``raw`` keeps the harness-native shape so adapters can write back an output that matches
    the harness's schema (e.g. Claude Code's Bash ``{stdout, stderr, interrupted, isImage}``).
    """

    call: ToolCall
    text: str
    is_error: bool = False
    raw: Any = None
    meta: dict[str, Any] = field(default_factory=dict)  # modules annotate (ref ids, module name...)


class DecisionKind(str, enum.Enum):
    ALLOW = "allow"
    REWRITE_ARGS = "rewrite_args"
    SHORT_CIRCUIT = "short_circuit"


@dataclass
class Decision:
    """A module's verdict on a pending tool call."""

    kind: DecisionKind
    args: dict[str, Any] | None = None  # for REWRITE_ARGS
    result_text: str | None = None  # for SHORT_CIRCUIT
    module: str = ""

    @classmethod
    def rewrite(cls, args: dict[str, Any], module: str = "") -> Decision:
        return cls(DecisionKind.REWRITE_ARGS, args=args, module=module)

    @classmethod
    def short_circuit(cls, text: str, module: str = "") -> Decision:
        return cls(DecisionKind.SHORT_CIRCUIT, result_text=text, module=module)


@dataclass
class ModelRequest:
    """An outgoing model request as seen by the gateway (Anthropic Messages shape).

    ``body`` is the parsed JSON body; modules mutate a copy and return it.
    """

    body: dict[str, Any]
    provider: str = "anthropic"
    path: str = "/v1/messages"
    # Gateway-supplied hints, e.g. "token_scale": measured/estimated input-token ratio for this run.
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def model(self) -> str:
        return str(self.body.get("model", ""))

    @property
    def messages(self) -> list[dict[str, Any]]:
        return self.body.setdefault("messages", [])


@dataclass
class Action:
    """A priced option the Planner can choose at an event (plan §6.2)."""

    module: str
    name: str  # "leave" | "pd_out" | "compress" | "delegate" | "pointer" | ...
    tokens_added: int
    action_cost_usd: float = 0.0
    p_expand: float = 0.0
    expand_tokens: int = 0
    apply: Any = None  # callable producing the transformed ToolResult/Decision when chosen
