"""Per-model prices (USD per million tokens) and cost accounting over API usage fields.

Cache writes are 1.25x base input (5-minute TTL) and 2x (1-hour TTL). Cache-read multipliers are
model-specific: 0.1x on most models, 0.05x on Claude Opus 5.5, 0.025x on Claude Fable 5.1. That
difference matters for the masking break-even analysis (plan §6.3): the deeper the read discount,
the more expensive a cache rebuild is relative to the per-turn saving.

Source: Anthropic first-party list prices as of 2026-10. Override with a JSON file via
PRISM_PRICING={"model-prefix": {"input": .., "output": .., "cache_read": ..}}.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    write_5m_mult: float = 1.25
    write_1h_mult: float = 2.0
    # Tiered pricing (Claude Haiku 5.5): prompts above `tier_tokens` use the second price pair.
    tier_tokens: int | None = None
    tier_input: float | None = None
    tier_output: float | None = None


# Longest prefix wins, so specific ids precede family ids.
PRICES: dict[str, Price] = {
    "claude-fable-5-1": Price(10.0, 50.0, 0.25),
    "claude-mythos-5-1": Price(10.0, 50.0, 0.25),
    "claude-fable-5": Price(10.0, 50.0, 1.0),
    "claude-opus-5-5": Price(4.0, 20.0, 0.20),
    "claude-opus-5": Price(5.0, 25.0, 0.50),
    "claude-opus-4": Price(5.0, 25.0, 0.50),
    "claude-sonnet-5-5": Price(2.0, 10.0, 0.20),
    "claude-sonnet-5": Price(2.0, 10.0, 0.20),
    "claude-sonnet-4": Price(3.0, 15.0, 0.30),
    # Haiku 5.5 cache read assumed at the standard 0.1x of base input.
    "claude-haiku-5-5": Price(0.10, 0.50, 0.01, tier_tokens=100_000, tier_input=0.50,
                              tier_output=2.50),
    "claude-haiku-4-5": Price(1.0, 5.0, 0.10),
    # Deterministic offline mock upstream used in tests and dry runs.
    "mock": Price(1.0, 5.0, 0.10),
}

_SUFFIX_RE = re.compile(r"(\[1m\]|-\d{8})$")


def _load_overrides() -> dict[str, Price]:
    path = os.environ.get("PRISM_PRICING")
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {k: Price(**v) for k, v in data.items()}


def price_for(model: str) -> Price | None:
    m = _SUFFIX_RE.sub("", model.strip().lower())
    m = m.removeprefix("anthropic.").removeprefix("anthropic/")
    table = {**PRICES, **_load_overrides()}
    best = None
    for prefix in table:
        if m.startswith(prefix) and (best is None or len(prefix) > len(best)):
            best = prefix
    return table[best] if best else None


@dataclass
class Usage:
    input_tokens: int = 0  # uncached input only
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0
    output_tokens: int = 0

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_write_5m + self.cache_write_1h + self.cache_read

    def __add__(self, o: Usage) -> Usage:
        return Usage(self.input_tokens + o.input_tokens, self.cache_write_5m + o.cache_write_5m,
                     self.cache_write_1h + o.cache_write_1h, self.cache_read + o.cache_read,
                     self.output_tokens + o.output_tokens)

    @classmethod
    def from_api(cls, u: dict) -> Usage:
        """Parse an Anthropic ``usage`` object. ``cache_creation`` splits writes by TTL; without
        it, all writes are 5-minute writes (the API default)."""
        writes = int(u.get("cache_creation_input_tokens") or 0)
        split = u.get("cache_creation") or {}
        w1h = int(split.get("ephemeral_1h_input_tokens") or 0)
        w5m = int(split.get("ephemeral_5m_input_tokens") or (writes - w1h))
        return cls(int(u.get("input_tokens") or 0), max(w5m, 0), w1h,
                   int(u.get("cache_read_input_tokens") or 0), int(u.get("output_tokens") or 0))


def cost_usd(model: str, u: Usage) -> float | None:
    p = price_for(model)
    if p is None:
        return None
    pin, pout = p.input, p.output
    if p.tier_tokens is not None and u.total_input > p.tier_tokens:
        pin, pout = p.tier_input or pin, p.tier_output or pout
    # Cache multipliers apply to the base (tier-1) input price.
    dollars = (u.input_tokens * pin + u.cache_write_5m * p.input * p.write_5m_mult
               + u.cache_write_1h * p.input * p.write_1h_mult + u.cache_read * p.cache_read
               + u.output_tokens * pout)
    return dollars / 1_000_000
