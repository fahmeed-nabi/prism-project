"""M4 — tool-output compression / offloading (plan §4 M4).

Variants:
  truncate  baseline floor: head/tail lines, no reference, nothing recoverable
  dedupe    dependency-free compressor: folds near-duplicate lines, keeps error lines verbatim
  headroom  wraps Headroom's ``compress()`` pipeline (the existing backend, not reimplemented)

For every variant except ``truncate`` the original is stored and a ``prism_expand`` reference is
appended, so recovery is counted the same way as M1b and M2.
"""

from __future__ import annotations

import json
import re

from prism.core.module import PrismModule, register
from prism.core.runtime import source_key
from prism.core.session import Session
from prism.core.store import make_ref
from prism.core.text import estimate_tokens
from prism.core.types import Capability, ToolResult

ERROR_RE = re.compile(r"\b(error|fatal|exception|traceback|failed|failure|panic|critical)\b", re.IGNORECASE)
_NUM_RE = re.compile(r"0x[0-9a-f]+|\d+(\.\d+)?", re.IGNORECASE)


def describe_call(res: ToolResult) -> str:
    a = res.call.args
    detail = a.get("command") or a.get("file_path") or a.get("path") or a.get("pattern") or ""
    detail = str(detail).replace("\n", " ")
    if len(detail) > 80:
        detail = detail[:77] + "..."
    return f"{res.call.tool}({detail})" if detail else res.call.tool


def truncate(text: str, head: int, tail: int) -> str:
    lines = text.splitlines()
    if len(lines) <= head + tail:
        return text
    omitted = len(lines) - head - tail
    return "\n".join(lines[:head] + [f"... [{omitted} lines omitted] ..."] + lines[-tail:])


def dedupe(text: str, max_lines: int) -> str:
    """Fold consecutive lines that differ only in numbers; always keep error lines verbatim."""
    out: list[str] = []
    prev_shape, run = None, 0
    for line in text.splitlines():
        shape = _NUM_RE.sub("#", line)
        if shape == prev_shape and not ERROR_RE.search(line):
            run += 1
            continue
        if run:
            out.append(f"    ... (+{run} similar lines)")
        out.append(line)
        prev_shape, run = shape, 0
    if run:
        out.append(f"    ... (+{run} similar lines)")
    if len(out) > max_lines:
        keep = [i for i, line in enumerate(out) if ERROR_RE.search(line)]
        head = list(range(min(max_lines // 2, len(out))))
        tail = list(range(max(len(out) - max_lines // 4, 0), len(out)))
        chosen = sorted(set(head) | set(tail) | set(keep[: max_lines // 4]))
        compact, last = [], -1
        for i in chosen:
            if i != last + 1:
                compact.append(f"    ... [{i - last - 1} lines omitted]")
            compact.append(out[i])
            last = i
        out = compact
    return "\n".join(out)


def headroom_compress(text: str, call_desc: str, model: str) -> str:
    try:
        import headroom
    except ImportError as e:  # pragma: no cover - optional dependency
        raise RuntimeError("m4_offload variant 'headroom' needs `pip install prism[headroom]`") from e
    msgs = [
        {"role": "user", "content": f"Tool output from {call_desc}"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "tool", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": text}]},
    ]
    r = headroom.compress(msgs, model=model, protect_recent=0)
    content = r.messages[-1]["content"][0]["content"]
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else json.dumps(content)


@register
class Offload(PrismModule):
    name = "m4_offload"
    requires = frozenset({Capability.TOOL_OUTPUT_REWRITE})
    planner_role = "transform"
    defaults = {
        "variant": "headroom",  # truncate | dedupe | headroom
        "threshold_tokens": 2000,
        "head_lines": 40,
        "tail_lines": 40,
        "max_lines": 120,
        "headroom_model": "claude-sonnet-4-5",
    }

    def _compress(self, res: ToolResult) -> str:
        if self.variant == "truncate":
            return truncate(res.text, self.head_lines, self.tail_lines)
        if self.variant == "dedupe":
            return dedupe(res.text, self.max_lines)
        if self.variant == "headroom":
            return headroom_compress(res.text, describe_call(res), self.headroom_model)
        raise ValueError(f"m4_offload: unknown variant {self.variant!r}")

    def on_tool_result(self, res: ToolResult, s: Session) -> ToolResult | None:
        before = estimate_tokens(res.text)
        if before < self.threshold_tokens:
            return None
        body = self._compress(res)
        after = estimate_tokens(body)
        if after >= before:
            return None
        desc = describe_call(res)
        if self.variant == "truncate":
            text = body
            ref = None
        else:
            ref = make_ref(s.run_id, res.call.call_id, self.name, res.text)
            s.store.put_artifact(ref, s.run_id, self.name, source_key(res.call), res.text)
            text = (f"{body}\n[Prism: output of {desc} compressed {before:,} -> {after:,} tokens. "
                    f'Full output: prism_expand(ref="{ref}")]')
        s.log("transform", self.name, variant=self.variant, tool=res.call.tool,
              call_id=res.call.call_id, tokens_before=before, tokens_after=estimate_tokens(text),
              ref=ref)
        return ToolResult(res.call, text, res.is_error, res.raw, {**res.meta, "module": self.name})
