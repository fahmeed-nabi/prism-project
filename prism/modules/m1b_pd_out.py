"""M1b — PD-Out: tiered progressive disclosure for tool outputs (plan §4 M1b, contribution C3).

A large output is replaced by
  Tier 0  shape summary: size, structure (JSON keys / CSV header / code outline / headings / log
          levels) and every error line verbatim
  Tier 1  intent-matched excerpts: BM25 over line chunks, query = call args + task
  Tier 2  the raw content via prism_expand(ref, lines | query)

``max_tier`` ablates the tiers (RQ2): 0 = T0 only, 1 = T0+T1, 2 = T0+T1+T2. Below tier 2 the
original is still stored (so re-runs are detectable as recovery debt) but no ref is advertised.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from prism.core.module import PrismModule, register
from prism.core.runtime import source_key
from prism.core.session import Session
from prism.core.store import make_ref
from prism.core.text import BM25, chunk_lines, estimate_tokens
from prism.core.types import Capability, ToolResult
from prism.modules.m4_offload import ERROR_RE, describe_call

_OUTLINE_RE = re.compile(
    r"^\s*(?:\d+[\t→ ]\s*)?(async\s+def|def|class|function|export|interface|struct|func|fn|"
    r"public|private|protected|impl|module|package)\b"
)
_LEVEL_RE = re.compile(r"\b(ERROR|WARN(?:ING)?|INFO|DEBUG|TRACE|FATAL|CRITICAL)\b")
_MAX_OUTLINE = 40


def _json_shape(obj: object, depth: int = 0) -> str:
    if isinstance(obj, dict):
        if depth >= 2:
            return f"object({len(obj)} keys)"
        items = list(obj.items())[:25]
        inner = ", ".join(f"{k}: {_json_shape(v, depth + 1)}" for k, v in items)
        more = f", ... +{len(obj) - 25} keys" if len(obj) > 25 else ""
        return "{" + inner + more + "}"
    if isinstance(obj, list):
        if not obj:
            return "[]"
        keys: Counter[str] = Counter()
        for it in obj[:200]:
            if isinstance(it, dict):
                keys.update(it.keys())
        if keys:
            return f"array[{len(obj)}] of objects with keys {sorted(keys)}"
        return f"array[{len(obj)}] of {type(obj[0]).__name__}"
    return type(obj).__name__


def shape_summary(text: str) -> list[str]:
    lines = text.splitlines()
    out = [f"size: {len(lines):,} lines, {len(text):,} chars, ~{estimate_tokens(text):,} tokens"]
    stripped = text.strip()
    if stripped[:1] in "[{":
        try:
            obj = json.loads(stripped)
            out.append("format: JSON")
            out.append("structure: " + _json_shape(obj))
            if isinstance(obj, list) and obj:
                out.append("first item: " + json.dumps(obj[0])[:300])
            return out
        except json.JSONDecodeError:
            pass
    if len(lines) >= 3:
        for delim, name in ((",", "CSV"), ("\t", "TSV")):
            n = lines[0].count(delim)
            if n >= 1 and all(line.count(delim) == n for line in lines[1:6]):
                out.append(f"format: {name}, {len(lines) - 1:,} data rows")
                out.append("header: " + lines[0][:300])
                out += ["row: " + row[:200] for row in lines[1:3]]
                return out
    levels = Counter(m.group(1) for line in lines if (m := _LEVEL_RE.search(line)))
    if sum(levels.values()) >= max(3, len(lines) // 10):
        out.append("format: log; levels " + ", ".join(f"{k}={v}" for k, v in levels.most_common()))
        out.append(f"first line: {lines[0][:200]}")
        out.append(f"last line: {lines[-1][:200]}")
    outline = [(i + 1, line.strip()) for i, line in enumerate(lines) if _OUTLINE_RE.match(line)]
    if outline:
        out.append(f"outline ({len(outline)} definitions):")
        out += [f"  L{n}: {line[:150]}" for n, line in outline[:_MAX_OUTLINE]]
        if len(outline) > _MAX_OUTLINE:
            out.append(f"  ... +{len(outline) - _MAX_OUTLINE} more")
    heads = [(i + 1, line) for i, line in enumerate(lines) if line.startswith("#")]
    if heads and not outline:
        out.append("headings:")
        out += [f"  L{n}: {h[:150]}" for n, h in heads[:_MAX_OUTLINE]]
    return out


def error_lines(text: str, cap: int) -> list[str]:
    hits = [(i + 1, line) for i, line in enumerate(text.splitlines()) if ERROR_RE.search(line)]
    out = [f"  L{n}: {line[:300]}" for n, line in hits[:cap]]
    if len(hits) > cap:
        out.append(f"  ... +{len(hits) - cap} more error lines")
    return out


@register
class PDOut(PrismModule):
    name = "m1b_pd_out"
    requires = frozenset({Capability.TOOL_OUTPUT_REWRITE})
    planner_role = "transform"
    defaults = {
        "threshold_tokens": 2000,
        "max_tier": 2,
        "chunk_lines": 20,
        "tier1_chunks": 3,
        "max_error_lines": 25,
    }

    def on_tool_result(self, res: ToolResult, s: Session) -> ToolResult | None:
        before = estimate_tokens(res.text)
        if before < self.threshold_tokens:
            return None
        ref = make_ref(s.run_id, res.call.call_id, self.name, res.text)
        s.store.put_artifact(ref, s.run_id, self.name, source_key(res.call), res.text)
        desc = describe_call(res)
        parts = ["## Shape", *shape_summary(res.text)]
        errs = error_lines(res.text, self.max_error_lines)
        if errs:
            parts += ["## Error lines (verbatim)", *errs]
        shown = "a summary"
        if self.max_tier >= 1:
            chunks = chunk_lines(res.text, self.chunk_lines)
            query = " ".join(str(v) for v in res.call.args.values()) + " " + s.task_query()
            idx = BM25([c[2] for c in chunks]).top(query, self.tier1_chunks)
            if idx:
                shown = "a summary and the most relevant excerpts"
                parts.append("## Relevant excerpts")
                for i in sorted(idx):
                    a, b, body = chunks[i]
                    parts += [f"[lines {a}-{b}]", body]
        more = ""
        if self.max_tier >= 2:
            more = (f' Retrieve more with prism_expand(ref="{ref}", lines="START-END") or '
                    f'prism_expand(ref="{ref}", query="...").')
        header = (f"[Prism PD-Out: {desc} returned ~{before:,} tokens; showing {shown}.{more}]")
        text = header + "\n" + "\n".join(parts)
        after = estimate_tokens(text)
        if after >= before:
            return None
        s.log("transform", self.name, variant=f"tier{self.max_tier}", tool=res.call.tool,
              call_id=res.call.call_id, tokens_before=before, tokens_after=after,
              ref=ref if self.max_tier >= 2 else None)
        return ToolResult(res.call, text, res.is_error, res.raw, {**res.meta, "module": self.name})
