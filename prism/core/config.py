"""Prism configuration: one file enables/configures modules identically for every adapter.

Example (TOML)::

    [prism]
    db = "runs/prism.sqlite"

    [modules.m4_offload]
    variant = "headroom"        # "truncate" is the baseline
    threshold_tokens = 2000

    [modules.m2_masking]
    variant = "relevance"       # "recency" is the baseline
    context_window = 200000

A module section with ``enabled = false`` (or absent) is off.
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_DB = "runs/prism.sqlite"


@dataclass
class PrismConfig:
    db: str = DEFAULT_DB
    modules: dict[str, dict[str, Any]] = field(default_factory=dict)
    planner: dict[str, Any] = field(default_factory=dict)
    name: str = ""
    # Harness-specific adapter options, e.g. {"claude_code": {"wrap_bash": "auto"}}.
    adapters: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Third-party module files or import paths, loaded into every runtime (see docs/adding-a-module.md).
    plugins: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PrismConfig:
        top = d.get("prism", {})
        mods = {k: dict(v) for k, v in d.get("modules", {}).items()}
        return cls(db=top.get("db", DEFAULT_DB), modules=mods, planner=dict(d.get("planner", {})),
                   name=top.get("name", ""),
                   adapters={k: dict(v) for k, v in d.get("adapters", {}).items()},
                   plugins=list(top.get("plugins", [])))

    def adapter_option(self, adapter: str, key: str, default: Any = None) -> Any:
        return self.adapters.get(adapter, {}).get(key, default)

    @classmethod
    def load(cls, path: str | Path | None = None) -> PrismConfig:
        path = path or os.environ.get("PRISM_CONFIG")
        if not path:
            return cls()
        p = Path(path)
        text = p.read_text(encoding="utf-8")
        data = tomllib.loads(text) if p.suffix == ".toml" else json.loads(text)
        cfg = cls.from_dict(data)
        if not cfg.name:
            cfg.name = p.stem
        return cfg

    def enabled_modules(self) -> dict[str, dict[str, Any]]:
        return {k: v for k, v in self.modules.items() if v.get("enabled", True)}

    def to_dict(self) -> dict[str, Any]:
        return {"prism": {"db": self.db, "name": self.name, "plugins": self.plugins},
                "modules": self.modules,
                "planner": self.planner, "adapters": self.adapters}

    def dumps(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)
