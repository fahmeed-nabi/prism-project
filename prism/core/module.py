"""The module API (plan §5.3). A new optimization subclasses ``PrismModule``, declares the
capabilities it needs, overrides the hooks it uses, and registers itself with ``@register``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from prism.core.types import Action, Capability, Decision, ModelRequest, ToolCall, ToolResult

if TYPE_CHECKING:
    from prism.core.session import Session

REGISTRY: dict[str, type[PrismModule]] = {}


def register(cls: type[PrismModule]) -> type[PrismModule]:
    REGISTRY[cls.name] = cls
    return cls


@dataclass
class Event:
    """A decision point for the Planner (plan §6.2)."""

    kind: str  # "post_tool" | "pre_tool" | "request" | "large_context"
    result: ToolResult | None = None
    call: ToolCall | None = None


class PrismModule:
    name: ClassVar[str] = ""
    requires: ClassVar[frozenset[Capability]] = frozenset()
    # Parameter defaults; config values override them. "variant" selects baseline vs prism.
    defaults: ClassVar[dict[str, Any]] = {}

    def __init__(self, **params: Any):
        unknown = set(params) - set(self.defaults) - {"enabled", "native"}
        if unknown:
            raise ValueError(f"{self.name}: unknown parameters {sorted(unknown)}")
        self.params = {**self.defaults, **params}

    def __getattr__(self, item: str) -> Any:
        params = self.__dict__.get("params", {})
        if item in params:
            return params[item]
        raise AttributeError(item)

    # Hooks: return None for "no change".
    def on_request(self, req: ModelRequest, s: Session) -> ModelRequest | None:
        return None

    def on_tool_call(self, call: ToolCall, s: Session) -> Decision | None:
        return None

    def on_tool_result(self, res: ToolResult, s: Session) -> ToolResult | None:
        return None

    def candidate_actions(self, ev: Event, s: Session) -> list[Action]:
        return []

    # Output-rewriting modules the Planner arbitrates between (plan §6.2); others always chain.
    planner_role: str = ""

    def eligible(self, res: ToolResult, s: Session) -> bool:
        """Would this module act on ``res``? (No side effects: the Planner asks before pricing.)"""
        from prism.core.text import estimate_tokens

        return estimate_tokens(res.text) >= self.params.get("threshold_tokens", 0)

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "requires": sorted(c.value for c in self.requires),
                "params": self.params}
