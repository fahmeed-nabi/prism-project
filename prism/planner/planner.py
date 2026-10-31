"""Planner: myopic, cache-aware arbitration of a tool output (plan §6.2–6.3).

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

v2 options (off by default, so ``{"enabled": true}`` stays v1):
  readback    an output that reads back a file the harness persisted is priced as its own
              content class: the agent asked for the full content, and a summary of it is likely
              to be read again (Planner audit, diff_review)
  tie_margin  a module must beat leaving the output alone by this fraction of leave's cost; a
              smaller gap is within the priors' error, and the no-op carries no recovery risk
  pessimism   price recovery at an upper confidence bound on p_expand (Wilson, z = pessimism)
              instead of its mean, and price a content class the module was never measured on
              as "the agent reads all of it back once" instead of borrowing the module's
              average over other classes. Leaving an output carries no such uncertainty, so
              without evidence the Planner leaves it alone. Motivated by leave-one-task-out
              replay: each content class was measured on essentially one task, and borrowed
              averages chose actions the held-out data shows are the worst (doc_qa: M1b)

v3 option (off by default):
  leave_debt  charge leaving an output alone for the re-reads it gets anyway (``priors.leave``,
              measured per content class with the same source-key rule as a module's re-reads),
              so a module pays only for the recovery its rewrite adds. Without it, a module's
              whole p_expand counts against it and delegation is overcharged (F25, F29). Leave's
              debt is priced at its mean even under ``pessimism``: the upper bound and the
              full-read-back fallback express doubt about acting, not about the no-op

v4 option (off by default):
  failure_usd  the price of a wrong answer. Each option is charged it times its measured chance
               of one (``p_fail``: the share of runs that answered wrong among those where the
               module rewrote that class, or where that class was left alone; F30). The suggested
               price is the mean cost of a run (``priors.run_usd``): a wrong answer wastes the
               run. Measured means only, even under ``pessimism`` (see ``Planner.fail``)

  Cost(a) += failure_usd * p_fail(a)

  relative_expand  price an expansion as the measured share of the output it recovers
                   (``expand_ratio``) times this output's size, instead of the class's absolute
                   mean. A class pools outputs of every size (diffs of 3K and 25K tokens), and
                   recovery scales with what was hidden (F36)
  measured_turn    price one more main-model call at what the run's recent calls cost (gateway
                   telemetry, ``Prices.turn_usd``) instead of a cache read of the context plus
                   300 output tokens. Live, a turn costs about three times the formula: the
                   formula has no cache writes in it (F36). Every expansion is a turn, so this is
                   what makes paging through a summarized diff as dear as it is

v5 option (off by default):
  outcome_priors  where a module's end-to-end effect on a class has been measured
                  (``priors.outcomes``: the paired change in run cost per token rewritten, from
                  the single-module and Planner runs), price the option as leave plus that
                  effect times this output's size, instead of the token accounting. The
                  accounting estimates exactly this quantity from parts (tokens kept, worker
                  cost, recovery); the measurement carries what the parts miss: the turns the
                  agent adds or saves, how it pages through a summary (F37). Under
                  ``pessimism`` the effect is taken ``z`` standard errors toward zero saving;
                  unmeasured or thinly measured (< ``min_outcome_runs``) pairs keep the
                  accounting. Outcomes are never borrowed across classes

Control (off by default):
  idle  price every output and log the decision exactly as above, but never apply it: the
        output is always left alone. A run with the Planner idle carries everything else a
        Planner run carries (the hooks' work per tool event, the modules loaded, the Bash
        exit-code wrapper, the prism_expand tool) and none of its rewrites, so paired against
        the baseline it measures the cost of Prism's presence, and paired against the live
        Planner the cost of its decisions (F43: on real repositories, cells where the Planner
        decided nothing still differed from the baseline). The logged ``would`` field is the
        option the Planner would have applied

Every decision logs its inputs (size, class, prices, eligible modules), so ``replay`` can price
the same decision again under other priors, e.g. priors calibrated without the task (§6.4).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from prism.core.session import Session
from prism.core.text import estimate_tokens
from prism.core.types import ToolResult, classify_tool
from prism.gateway.pricing import price_for
from prism.modules.m3_delegate import content_class
from prism.planner.priors import Prior, Priors

DEFAULT_MODEL = "claude-sonnet-4-6"
DEFAULT_CONTEXT = 40_000
TURN_OUTPUT_TOKENS = 300  # a short tool-calling turn
READBACK = "readback"


def upper_bound(p: float, n: int, z: float) -> float:
    """Wilson score upper bound for a rate ``p`` measured ``n`` times; 1 when never measured."""
    if n <= 0:
        return 1.0
    centre = p + z * z / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return min(1.0, (centre + spread) / (1 + z * z / n))


@dataclass
class Option:
    module: str  # "" = leave
    tokens: float
    keep_usd: float
    action_usd: float
    debt_usd: float
    fail_usd: float = 0.0  # the chance of a wrong answer, priced (failure_usd)
    measured_usd: float | None = None  # the option priced by its measured outcome (outcome_priors)

    @property
    def cost(self) -> float:
        if self.measured_usd is not None:
            return self.measured_usd
        return self.keep_usd + self.action_usd + self.debt_usd + self.fail_usd

    def as_dict(self) -> dict[str, Any]:
        d = {"module": self.module or "leave", "tokens": round(self.tokens),
             "cost_usd": round(self.cost, 5), "keep": round(self.keep_usd, 5),
             "action": round(self.action_usd, 5), "debt": round(self.debt_usd, 5),
             "fail": round(self.fail_usd, 5)}
        if self.measured_usd is not None:
            d["measured"] = round(self.measured_usd, 5)
        return d


@dataclass
class Prices:
    """Per-token dollars for the run's main model, as this run is actually billed, and what one
    of its recent main-model turns actually cost (``turn_usd``: the mean over the last three)."""

    p_in: float
    p_out: float
    p_read: float
    write_mult: float
    context: int
    turn_usd: float = 0.0

    @classmethod
    def for_session(cls, s: Session, until: float | None = None) -> Prices:
        """Prices as of now, or as of time ``until`` (replaying an earlier decision)."""
        mains = [r for r in s.store.requests(s.run_id) if r["role"] == "main" and r["status"] == 200
                 and (until is None or r["ts"] <= until)]
        last = mains[-1] if mains else None
        p = price_for((last or {}).get("model") or DEFAULT_MODEL) or price_for(DEFAULT_MODEL)
        one_hour = any((r["cache_write_1h"] or 0) > 0 for r in mains[-3:])
        ctx = sum((last or {}).get(k) or 0 for k in ("input_tokens", "cache_write_5m",
                                                      "cache_write_1h", "cache_read"))
        turn = sum(r["cost_usd"] or 0 for r in mains[-3:]) / len(mains[-3:]) if mains else 0.0
        return cls(p.input / 1e6, p.output / 1e6, p.cache_read / 1e6,
                   p.write_1h_mult if one_hour else p.write_5m_mult, ctx or DEFAULT_CONTEXT,
                   round(turn, 6))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Planner:
    def __init__(self, priors: Priors | None = None, latency_usd_per_s: float = 0.0005,
                 horizon: float | None = None, readback: bool = False, tie_margin: float = 0.0,
                 pessimism: float = 0.0, leave_debt: bool = False, failure_usd: float = 0.0,
                 relative_expand: bool = False, measured_turn: bool = False,
                 outcome_priors: bool = False, min_outcome_runs: int = 3, idle: bool = False):
        self.priors = priors or Priors.load()
        self.latency_usd_per_s = latency_usd_per_s
        self.horizon = self.priors.remaining_calls if horizon is None else horizon
        self.readback = readback
        self.tie_margin = tie_margin
        self.pessimism = pessimism
        self.leave_debt = leave_debt
        self.failure_usd = failure_usd
        self.relative_expand = relative_expand
        self.measured_turn = measured_turn
        self.outcome_priors = outcome_priors
        self.min_outcome_runs = min_outcome_runs
        self.idle = idle

    # -- pricing ------------------------------------------------------------------------------
    def keep(self, tokens: float, pr: Prices) -> float:
        """A token entering the context: written to the cache now, read on each later call."""
        return tokens * pr.p_in * (pr.write_mult + self.horizon * pr.p_read / pr.p_in)

    def one_more_turn(self, pr: Prices) -> float:
        """An extra main-model call: what the run's recent calls cost (measured_turn), else a
        cache read of the context plus a short output. The formula omits what a turn also
        writes to the cache (the last output, the new tool result, at the 1h write rate), and
        in live runs under-prices a turn about threefold (F36)."""
        if self.measured_turn and pr.turn_usd > 0:
            return pr.turn_usd
        return pr.context * pr.p_read + TURN_OUTPUT_TOKENS * pr.p_out

    def debt(self, p_expand: float, tokens: float, calls: float, pr: Prices) -> float:
        return p_expand * (self.keep(tokens, pr) + calls * self.one_more_turn(pr))

    def expand_tokens(self, prior: Prior, n: int) -> float:
        """Tokens an expansion recovers: the measured mean, or (relative_expand) the measured
        share of the output that was hidden, times this output's size."""
        return prior.expand_ratio * n if self.relative_expand else prior.expand_tokens

    def prior_debt(self, prior: Prior, n: int, pr: Prices) -> float:
        """Expected recovery debt under ``prior``: its mean, or (pessimism) an upper bound, with
        a never-observed expansion priced as reading the whole output back in one call."""
        tokens = self.expand_tokens(prior, n)
        if self.pessimism <= 0:
            return self.debt(prior.p_expand, tokens, prior.expand_calls, pr)
        tokens, calls = (tokens, prior.expand_calls) if tokens else (n, 1.0)
        return self.debt(upper_bound(prior.p_expand, prior.n, self.pessimism), tokens, calls, pr)

    def leave_prior_debt(self, cls: str, n: int, pr: Prices) -> float:
        """The re-reads an output left alone gets anyway (v3); 0 when the option is off."""
        if not self.leave_debt:
            return 0.0
        prior = self.priors.get_leave(cls, strict=self.pessimism > 0)
        return self.debt(prior.p_expand, self.expand_tokens(prior, n), prior.expand_calls, pr)

    def fail(self, prior: Prior) -> float:
        """The chance of a wrong answer under ``prior``, priced at ``failure_usd``. Always the
        measured mean, pessimism or not: a wrong answer is a rare event measured on ~10-20 runs
        per cell, and an upper bound on 0 of 20 (4.5% at z = 1) priced at a run's cost outweighs
        the whole saving on a small output, so no module could act on one. Zero observed
        failures price as zero; a never-measured class borrows the module's average."""
        return self.failure_usd * prior.p_fail if self.failure_usd > 0 else 0.0

    def measured(self, name: str, cls: str, n: int, leave_usd: float) -> float | None:
        """The option priced by its measured end-to-end effect (outcome_priors): leave's cost
        plus the module's measured dollars per token rewritten on this class, times this
        output's size; under pessimism, at an upper bound (z standard errors). None when the
        option is off or the effect was measured on fewer than ``min_outcome_runs`` runs."""
        oc = self.priors.get_outcome(name, cls) if self.outcome_priors else None
        if oc is None or oc.runs < self.min_outcome_runs:
            return None
        rate = oc.usd_per_mtok + (self.pessimism * oc.se_per_mtok if self.pessimism > 0 else 0.0)
        return leave_usd + rate * n / 1e6

    def price(self, n: int, cls: str, kind: str, visible: int | None, modules: list[str],
              pr: Prices) -> list[Option]:
        """Every option for an output of ``n`` tokens, cheapest first."""
        strict = self.pessimism > 0
        leave_fail = self.fail(self.priors.get_leave(cls, strict=strict))
        if visible is not None and visible < n:  # the harness already shows only a preview
            leave = Option("", visible, self.keep(visible, pr), 0.0,
                           self.prior_debt(self.priors.get_native(kind), n, pr), leave_fail)
        else:
            leave = Option("", n, self.keep(n, pr), 0.0, self.leave_prior_debt(cls, n, pr), leave_fail)
        opts = [leave]
        for name in modules:
            prior = self.priors.get(name, cls, strict=strict)
            tokens = prior.ratio * n
            action = 0.0
            if name == "m3_delegate":
                action = (self.priors.worker_usd_per_token * n
                          + self.latency_usd_per_s * self.priors.worker_seconds)
            opts.append(Option(name, tokens, self.keep(tokens, pr), action,
                               self.prior_debt(prior, n, pr), self.fail(prior),
                               self.measured(name, cls, n, leave.cost)))
        return sorted(opts, key=lambda o: o.cost)

    def classify(self, res: ToolResult) -> str:
        if self.readback and res.meta.get("native_readback"):
            return READBACK
        return content_class(res.call, res.text)

    def options(self, res: ToolResult, s: Session, modules: list[Any]) -> tuple[str, list[Option]]:
        cls = self.classify(res)
        return cls, self.price(estimate_tokens(res.text), cls, res.call.kind,
                               res.meta.get("native_visible_tokens"), [m.name for m in modules],
                               Prices.for_session(s))

    def ranked(self, opts: list[Option]) -> list[Option]:
        """The options worth trying, in order: modules that beat leave by the margin, then leave."""
        leave = next(o for o in opts if not o.module)
        bar = leave.cost * (1 - self.tie_margin)
        return [o for o in opts if o.module and o.cost < bar] + [leave]

    def choice(self, opts: list[Option]) -> str:
        """The option ``decide`` tries first ("leave" when no module clears the margin)."""
        return self.ranked(opts)[0].module or "leave"

    # -- decision -----------------------------------------------------------------------------
    def decide(self, res: ToolResult, s: Session, modules: list[Any]) -> ToolResult | None:
        """Apply the cheapest option that clears the margin. A module that declines its turn
        (returns None) falls through to the next; reaching "leave" keeps the output as it is."""
        eligible = [m for m in modules if m.eligible(res, s)]
        if not eligible:
            return None
        pr = Prices.for_session(s)
        cls = self.classify(res)
        n = estimate_tokens(res.text)
        visible = res.meta.get("native_visible_tokens")
        opts = self.price(n, cls, res.call.kind, visible, [m.name for m in eligible], pr)
        by_name = {m.name: m for m in eligible}
        chosen, out = "leave", None
        for o in self.ranked(opts):
            if not o.module or self.idle:
                break
            # applying can take a while (M3's worker call); the decision itself is made now
            s.log("plan_apply", o.module, call_id=res.call.call_id, cost_usd=round(o.cost, 5))
            out = by_name[o.module].on_tool_result(res, s)
            if out is not None:
                chosen = o.module
                break
        s.log("plan", chosen if out is not None else "", call_id=res.call.call_id,
              tool=res.call.tool, tool_kind=res.call.kind, content_class=cls,
              base_class=content_class(res.call, res.text), tokens=n, native_visible=visible,
              readback=bool(res.meta.get("native_readback")), chosen=chosen,
              tie_margin=self.tie_margin, pessimism=self.pessimism, leave_debt=self.leave_debt,
              failure_usd=self.failure_usd, relative_expand=self.relative_expand,
              measured_turn=self.measured_turn, outcome_priors=self.outcome_priors,
              idle=self.idle, would=self.choice(opts),
              prices=pr.as_dict(), options=[o.as_dict() for o in opts])
        return out


def replay(plan: dict[str, Any], planner: Planner, pr: Prices | None = None,
           readback: bool | None = None) -> list[Option]:
    """Price a logged decision (a ``plan`` event's data) again under ``planner``'s priors.

    Events logged before v2 carry neither prices nor the read-back flag: pass ``pr`` (prices at
    the event's time) and ``readback`` (whether the call read back a persisted output)."""
    pr = pr or Prices(**plan["prices"])
    readback = plan.get("readback", False) if readback is None else readback
    cls = READBACK if planner.readback and readback else plan.get("base_class",
                                                                  plan["content_class"])
    modules = [o["module"] for o in plan["options"] if o["module"] != "leave"]
    return planner.price(plan["tokens"], cls, plan.get("tool_kind") or classify_tool(plan["tool"]),
                         plan.get("native_visible"), modules, pr)
