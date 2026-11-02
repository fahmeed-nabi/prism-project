"""Loads configured modules against an adapter's capabilities and dispatches hooks.

A module whose required capabilities the adapter can't provide is refused and reported — never
silently skipped (plan §5.2).
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import pkgutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prism.adapters.base import native_overlaps, native_policy
from prism.core.module import REGISTRY, PrismModule
from prism.core.session import Session
from prism.core.types import (
    Capability,
    Decision,
    DecisionKind,
    ModelRequest,
    ToolCall,
    ToolResult,
)


def load_builtin_modules() -> None:
    import prism.modules as pkg

    for info in pkgutil.iter_modules(pkg.__path__):
        importlib.import_module(f"{pkg.__name__}.{info.name}")


def load_plugins(plugins: list[str]) -> None:
    """Import third-party modules so their ``@register`` runs: a ``.py`` file path or a dotted
    import path. Hooks run in fresh processes, so file paths should be absolute."""
    for ref in plugins:
        if ref.endswith(".py"):
            path = Path(ref)
            name = "prism_plugin_" + hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:10]
            if name in sys.modules:
                continue
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise ImportError(f"cannot load plugin {ref}")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
        else:
            importlib.import_module(ref)


def source_key(call: ToolCall) -> str:
    """Identity of the underlying content a call reads, used to detect re-reads (recovery debt)."""
    a = call.args
    if call.kind == "read":
        return "read:" + str(a.get("file_path") or a.get("path") or "")
    if call.kind == "shell":
        return "shell:" + str(a.get("command", ""))
    return f"{call.tool}:" + ",".join(f"{k}={a[k]}" for k in sorted(a))


_LAYER_HOOKS = {"request": ("on_request",), "tool": ("on_tool_call", "on_tool_result")}


def _implements(mod_cls: type[PrismModule], layer: str) -> bool:
    return any(getattr(mod_cls, h) is not getattr(PrismModule, h) for h in _LAYER_HOOKS[layer])


def is_prism_tool(call: ToolCall) -> bool:
    return call.tool.startswith("prism_") or "__prism__" in call.tool


@dataclass
class Unavailable:
    module: str
    missing: list[str]


@dataclass
class Runtime:
    session: Session
    capabilities: frozenset[Capability]
    modules: list[PrismModule] = field(default_factory=list)
    unavailable: list[Unavailable] = field(default_factory=list)
    deferred: list[tuple[str, list[str]]] = field(default_factory=list)  # (module, native features)
    planner: Any = None  # prism.planner.Planner when config [planner] enabled = true

    @classmethod
    def build(cls, session: Session, capabilities: frozenset[Capability] | set[Capability],
              layer: str | None = None) -> Runtime:
        """``layer`` restricts loading to modules that implement that layer's hooks:
        "request" (gateway: on_request) or "tool" (adapters: on_tool_call/on_tool_result)."""
        load_builtin_modules()
        load_plugins(session.config.plugins)
        rt = cls(session=session, capabilities=frozenset(capabilities))
        session.capabilities = rt.capabilities
        for name, params in session.config.enabled_modules().items():
            if name not in REGISTRY:
                raise KeyError(f"unknown module {name!r}; known: {sorted(REGISTRY)}")
            mod_cls = REGISTRY[name]
            if layer is not None and not _implements(mod_cls, layer):
                continue
            missing = sorted(c.value for c in mod_cls.requires - rt.capabilities)
            if missing:
                rt.unavailable.append(Unavailable(name, missing))
                continue
            overlap = native_overlaps(session.harness, name)
            if overlap and native_policy(params) == "defer":
                rt.deferred.append((name, [f.name for f in overlap]))
                continue
            rt.modules.append(mod_cls(**{k: v for k, v in params.items()
                                         if k not in ("enabled", "native")}))
        pcfg = session.config.planner
        if pcfg.get("enabled") and layer != "request":
            from prism.planner.planner import Planner
            from prism.planner.priors import Priors

            rt.planner = Planner(Priors.load(pcfg.get("priors")),
                                 latency_usd_per_s=pcfg.get("latency_usd_per_s", 0.0005),
                                 horizon=pcfg.get("horizon"),
                                 readback=pcfg.get("readback", False),
                                 tie_margin=pcfg.get("tie_margin", 0.0),
                                 pessimism=pcfg.get("pessimism", 0.0),
                                 leave_debt=pcfg.get("leave_debt", False),
                                 failure_usd=pcfg.get("failure_usd", 0.0),
                                 relative_expand=pcfg.get("relative_expand", False),
                                 measured_turn=pcfg.get("measured_turn", False),
                                 outcome_priors=pcfg.get("outcome_priors", False),
                                 min_outcome_runs=pcfg.get("min_outcome_runs", 3),
                                 idle=pcfg.get("idle", False))
        return rt

    def report_unavailable(self) -> None:
        for u in self.unavailable:
            self.session.log("module_unavailable", u.module, missing=u.missing,
                             harness=self.session.harness)
        for name, features in self.deferred:
            self.session.log("module_deferred", name, native=features, harness=self.session.harness)

    # -- dispatch ---------------------------------------------------------------------------
    def on_request(self, req: ModelRequest) -> tuple[ModelRequest, list[str]]:
        applied = []
        for m in self.modules:
            out = m.on_request(req, self.session)
            if out is not None:
                req = out
                applied.append(m.name)
        return req, applied

    def on_tool_call(self, call: ToolCall) -> Decision | None:
        if is_prism_tool(call):
            return None
        self._note_reread(call)
        final: Decision | None = None
        for m in self.modules:
            d = m.on_tool_call(call, self.session)
            if d is None:
                continue
            d.module = d.module or m.name
            if d.kind == DecisionKind.SHORT_CIRCUIT:
                self.session.log("short_circuit", m.name, tool=call.tool, call_id=call.call_id)
                return d
            if d.kind == DecisionKind.REWRITE_ARGS and d.args is not None:
                call = ToolCall(call.tool, d.args, call.call_id, call.kind)
                final = d
        return final

    def on_tool_result(self, res: ToolResult) -> ToolResult | None:
        """Chain modules in config order. Size-triggered modules naturally stop claiming an output
        once an earlier module has shrunk it, so "naive stack" = first claimant wins."""
        if is_prism_tool(res.call):
            return None  # never re-compress an expansion
        changed = False
        arbitrated = [m for m in self.modules if self.planner and m.planner_role == "transform"]
        for m in self.modules:
            if m in arbitrated:
                continue
            out = m.on_tool_result(res, self.session)
            if out is not None:
                res, changed = out, True
        if arbitrated:  # Planner: one priced choice instead of first-claimant-wins
            out = self.planner.decide(res, self.session, arbitrated)
            if out is not None:
                res, changed = out, True
        return res if changed else None

    def _note_reread(self, call: ToolCall) -> None:
        """A read of content Prism already replaced (offloaded, masked, delegated) is recovery
        debt even when the agent bypasses prism_expand."""
        key = source_key(call)
        prior = self.session.store.artifacts_for_source(self.session.run_id, key)
        if prior:
            self.session.log("reread", prior[0]["module"], source=key, call_id=call.call_id,
                             refs=[p["ref"] for p in prior])
