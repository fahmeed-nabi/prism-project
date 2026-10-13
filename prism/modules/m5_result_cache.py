"""M5 — tool-result caching (plan §4 M5).

Variants:
  exact      baseline memoization on (tool, args) with a TTL. Serves the cached output even if
             the workspace changed in between — the imprecise-invalidation failure mode the
             literature warns about, kept deliberately as the baseline.
  workspace  key = (tool, args, digest of the state the call depends on): the file for reads, the
             tracked tree for searches and read-only shell commands. Delta-aware:
               * same key and the earlier output is still resident -> short pointer
               * same call, file changed -> unified diff against the earlier output
             Pointers are registered in the residency ledger so M2 never masks their target.

Execution short-circuiting (skip re-running the tool) needs TOOL_SHORT_CIRCUIT and is opt-in
(``short_circuit = true``). On Claude Code it is realized as a deny-with-reason, which the model
sees as a tool error; without it, M5 saves tokens but not execution time.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
from pathlib import Path

from prism.core.module import PrismModule, register
from prism.core.session import Session
from prism.core.text import estimate_tokens
from prism.core.types import Capability, Decision, ToolCall, ToolResult
from prism.core.workspace import file_digest, tree_digest
from prism.modules.m2_masking import LEDGER_MASK, LEDGER_POINTER

_READONLY_SHELL = re.compile(
    r"^\s*(cat|head|tail|ls|find|grep|rg|wc|tree|stat|du|file|git\s+(status|log|diff|show|ls-files|grep)"
    r"|pytest|python3?\s+-m\s+pytest)\b"
)
_SHELL_WRITES = re.compile(r">|\btee\b|\brm\b|\bmv\b|\bcp\b|\bsed\s+-i|;|&&|\|\|")


def cacheable(call: ToolCall) -> bool:
    if call.kind in ("read", "search"):
        return True
    if call.kind == "shell":
        cmd = str(call.args.get("command", ""))
        return bool(_READONLY_SHELL.match(cmd)) and not _SHELL_WRITES.search(cmd)
    return False


def _args_key(call: ToolCall) -> str:
    return hashlib.sha1(f"{call.tool}\0{json.dumps(call.args, sort_keys=True)}".encode()).hexdigest()


@register
class ResultCache(PrismModule):
    name = "m5_result_cache"
    requires = frozenset({Capability.TOOL_OUTPUT_REWRITE})
    defaults = {
        "variant": "workspace",  # workspace | exact
        "ttl_s": 300,
        "min_tokens": 200,
        "diff": True,
        "short_circuit": False,
    }

    def state(self, call: ToolCall, s: Session) -> str:
        if call.kind == "read":
            p = Path(str(call.args.get("file_path") or call.args.get("path") or ""))
            if not p.is_absolute():
                p = Path(s.workspace) / p
            return "f:" + file_digest(p)
        return "t:" + tree_digest(s.workspace)

    def _key(self, call: ToolCall, s: Session) -> tuple[str, str]:
        if self.variant == "exact":
            return "x:" + _args_key(call), ""
        st = self.state(call, s)
        return f"w:{_args_key(call)}:{st}", st

    def _resident(self, s: Session, call_id: str) -> bool:
        return s.store.ledger_get(s.run_id, LEDGER_MASK, call_id) is None

    def on_tool_call(self, call: ToolCall, s: Session) -> Decision | None:
        if not (self.short_circuit and Capability.TOOL_SHORT_CIRCUIT in s.capabilities):
            return None
        if not cacheable(call):
            return None
        key, _ = self._key(call, s)
        hit = s.store.cache_get(key)
        if hit is None:
            return None
        if self.variant == "exact":
            if time.time() - hit["created"] > self.ttl_s:
                return None
            s.log("cache_hit", self.name, mode="memo", call_id=call.call_id, prev=hit["call_id"])
            return Decision.short_circuit(hit["output"])
        if not self._resident(s, hit["call_id"]):
            return None
        s.store.ledger_put(s.run_id, LEDGER_POINTER, hit["call_id"], call.call_id)
        s.log("cache_hit", self.name, mode="skip", call_id=call.call_id, prev=hit["call_id"])
        return Decision.short_circuit(self._pointer(hit["call_id"]))

    @staticmethod
    def _pointer(prev_id: str) -> str:
        return (f"[Prism: result unchanged — identical to the earlier output of this same call "
                f"(tool_use_id {prev_id}); the files it depends on have not changed since.]")

    def on_tool_result(self, res: ToolResult, s: Session) -> ToolResult | None:
        call = res.call
        if res.is_error or not cacheable(call):
            return None
        key, st = self._key(call, s)
        hit = s.store.cache_get(key)
        latest = s.store.cache_get("a:" + _args_key(call)) if self.variant == "workspace" else None
        s.store.cache_put(key, s.run_id, call.tool, call.args, st, res.text, call.call_id)
        if self.variant == "workspace":
            s.store.cache_put("a:" + _args_key(call), s.run_id, call.tool, call.args, st, res.text,
                              call.call_id)
        tokens = estimate_tokens(res.text)
        if tokens < self.min_tokens:
            return None

        if self.variant == "exact":
            if hit and time.time() - hit["created"] <= self.ttl_s and hit["output"] != res.text:
                s.log("cache_hit", self.name, mode="memo_stale", call_id=call.call_id, prev=hit["call_id"])
                return ToolResult(call, hit["output"], False, res.raw, {**res.meta, "module": self.name})
            if hit and time.time() - hit["created"] <= self.ttl_s:
                s.log("cache_hit", self.name, mode="memo", call_id=call.call_id, prev=hit["call_id"])
            return None

        if hit and hit["output"] == res.text and self._resident(s, hit["call_id"]):
            s.store.ledger_put(s.run_id, LEDGER_POINTER, hit["call_id"], call.call_id)
            text = self._pointer(hit["call_id"])
            s.log("cache_hit", self.name, mode="pointer", call_id=call.call_id, prev=hit["call_id"],
                  tokens_before=tokens, tokens_after=estimate_tokens(text))
            return ToolResult(call, text, False, res.raw, {**res.meta, "module": self.name})

        if (self.diff and call.kind == "read" and latest and latest["output"] != res.text
                and self._resident(s, latest["call_id"])):
            diff = "\n".join(difflib.unified_diff(latest["output"].splitlines(), res.text.splitlines(),
                                                  "earlier", "now", n=3, lineterm=""))
            if estimate_tokens(diff) < tokens // 2:
                s.store.ledger_put(s.run_id, LEDGER_POINTER, latest["call_id"], call.call_id)
                text = (f"[Prism: this file changed since your earlier read (tool_use_id "
                        f"{latest['call_id']}); showing only the diff against that output.]\n{diff}")
                s.log("cache_hit", self.name, mode="diff", call_id=call.call_id,
                      prev=latest["call_id"], tokens_before=tokens, tokens_after=estimate_tokens(text))
                return ToolResult(call, text, False, res.raw, {**res.meta, "module": self.name})
        return None
