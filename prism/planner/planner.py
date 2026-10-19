"""Planner v1: myopic, cache-aware arbitration of a tool output (plan §6.2–6.3).

At a post-tool event the Planner prices every applicable option, including leaving the output
alone, and applies the cheapest:

  Cost(a) = keep(tokens_a)                         tokens entering the main context: one cache
                                                   write now + a cache read on each later call
          + action_cost(a)                         worker-model $ (M3) + its latency, priced
          + p_expand(a) * (keep(expand_tokens(a))  expected recovery debt: the tokens read back
                           + expand_calls(a) * one_more_turn)   and the extra main-model turns

Sizes, expansion behavior and worker cost come from measured priors (``priors.py``). Prices
come from the run itself: the model and cache TTL of its latest main-model request, read from
the gateway's telemetry. "Leave" is native-aware: when the harness already replaced the output
with a short preview (Claude Code's persisted outputs), leaving it costs the preview plus the
measured chance that the agent reads the full output back. That one term reproduces the full
matrix's rule "don't rewrite an output the harness already offloaded" (F20, F22) from prices
instead of a hard-coded exception.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from prism.core.session import Session
from prism.core.text import estimate_tokens
from prism.core.types import ToolResult
from prism.gateway.pricing import price_for
from prism.modules.m3_delegate import content_class
from prism.planner.priors import Priors

DEFAULT_MODEL = "claude-sonnet-4-6"
DEFAULT_CONTEXT = 40_000
TURN_OUTPUT_TOKENS = 300  # a short tool-calling turn


@dataclass
class Option:
    module: str  # "" = leave
    tokens: float
    keep_usd: float
    action_usd: float
    debt_usd: float

    @property
    def cost(self) -> float:
        return self.keep_usd + self.action_usd + self.debt_usd

    def as_dict(self) -> dict[str, Any]:
        return {"module": self.module or "leave", "tokens": round(self.tokens),
                "cost_usd": round(self.cost, 5), "keep": round(self.keep_usd, 5),
                "action": round(self.action_usd, 5), "debt": round(self.debt_usd, 5)}


@dataclass
class Prices:
    """Per-token dollars for the run's main model, as this run is actually billed."""

    p_in: float
    p_out: float
    p_read: float
    write_mult: float
    context: int

    @classmethod
    def for_session(cls, s: Session) -> Prices:
        mains = [r for r in s.store.requests(s.run_id) if r["role"] == "main" and r["status"] == 200]
        last = mains[-1] if mains else None
        p = price_for((last or {}).get("model") or DEFAULT_MODEL) or price_for(DEFAULT_MODEL)
        one_hour = any((r["cache_write_1h"] or 0) > 0 for r in mains[-3:])
        ctx = sum((last or {}).get(k) or 0 for k in ("input_tokens", "cache_write_5m",
                                                      "cache_write_1h", "cache_read"))
        return cls(p.input / 1e6, p.output / 1e6, p.cache_read / 1e6,
                   p.write_1h_mult if one_hour else p.write_5m_mult, ctx or DEFAULT_CONTEXT)


class Planner:
    def __init__(self, priors: Priors | None = None, latency_usd_per_s: float = 0.0005,
                 horizon: float | None = None):
        self.priors = priors or Priors.load()
        self.latency_usd_per_s = latency_usd_per_s
        self.horizon = self.priors.remaining_calls if horizon is None else horizon

    # -- pricing ------------------------------------------------------------------------------
    def keep(self, tokens: float, pr: Prices) -> float:
        """A token entering the context: written to the cache now, read on each later call."""
        return tokens * pr.p_in * (pr.write_mult + self.horizon * pr.p_read / pr.p_in)

    def one_more_turn(self, pr: Prices) -> float:
        return pr.context * pr.p_read + TURN_OUTPUT_TOKENS * pr.p_out

    def debt(self, p_expand: float, tokens: float, calls: float, pr: Prices) -> float:
        return p_expand * (self.keep(tokens, pr) + calls * self.one_more_turn(pr))

    def options(self, res: ToolResult, s: Session, modules: list[Any]) -> tuple[str, list[Option]]:
        pr = Prices.for_session(s)
        n = estimate_tokens(res.text)
        cls = content_class(res.call, res.text)
        visible = res.meta.get("native_visible_tokens")
        if visible is not None and visible < n:  # the harness already shows only a preview
            nat = self.priors.get_native(res.call.kind)
            leave = Option("", visible, self.keep(visible, pr), 0.0,
                           self.debt(nat.p_expand, nat.expand_tokens, nat.expand_calls, pr))
        else:
            leave = Option("", n, self.keep(n, pr), 0.0, 0.0)
        opts = [leave]
        for m in modules:
            prior = self.priors.get(m.name, cls)
            tokens = prior.ratio * n
            action = 0.0
            if m.name == "m3_delegate":
                action = (self.priors.worker_usd_per_token * n
                          + self.latency_usd_per_s * self.priors.worker_seconds)
            opts.append(Option(m.name, tokens, self.keep(tokens, pr), action,
                               self.debt(prior.p_expand, prior.expand_tokens, prior.expand_calls, pr)))
        return cls, sorted(opts, key=lambda o: o.cost)

    # -- decision -----------------------------------------------------------------------------
    def decide(self, res: ToolResult, s: Session, modules: list[Any]) -> ToolResult | None:
        """Apply the cheapest option. A module that declines its turn (returns None) falls
        through to the next cheapest; reaching "leave" keeps the output as it is."""
        eligible = [m for m in modules if m.eligible(res, s)]
        if not eligible:
            return None
        cls, opts = self.options(res, s, eligible)
        by_name = {m.name: m for m in eligible}
        chosen, out = "leave", None
        for o in opts:
            if not o.module:
                break
            out = by_name[o.module].on_tool_result(res, s)
            if out is not None:
                chosen = o.module
                break
        s.log("plan", chosen if out is not None else "", call_id=res.call.call_id,
              tool=res.call.tool, content_class=cls, tokens=estimate_tokens(res.text),
              native_visible=res.meta.get("native_visible_tokens"), chosen=chosen,
              options=[o.as_dict() for o in opts])
        return out
