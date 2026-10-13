"""M2 — cache- and relevance-aware context masking (plan §4 M2). Runs in the gateway.

On every request:
  1. Re-apply every earlier mask byte-for-byte (harnesses resend the original history).
  2. If estimated context >= trigger x window, mask old tool outputs until <= target x window.

Variants (same 75%/50% trigger, the ablation in plan §4):
  recency    observation-masking baseline: never touch the last ``keep_recent`` outputs; mask
             oldest first (Lindenbauer et al. 2025, M=10)
  relevance  mask superseded outputs first, then lowest BM25 relevance to the task (largest
             first among ties); never mask the working set (latest read of an edited file) or
             outputs referenced by a live M5 pointer

Masks are permanent: recorded in the residency ledger and never reworded or unmasked, so each
masking run costs at most one cache rebuild. Retrieval goes through prism_expand and is appended.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from prism.core.module import PrismModule, register
from prism.core.runtime import source_key
from prism.core.session import Session
from prism.core.store import make_ref
from prism.core.text import BM25, estimate_tokens
from prism.core.types import Capability, ModelRequest, ToolCall, ToolResult, classify_tool
from prism.modules.m4_offload import describe_call

LEDGER_MASK = "m2_mask"
LEDGER_POINTER = "m5_pointer"  # call ids referenced by M5 pointers: must stay resident


@dataclass
class _Result:
    msg_idx: int
    block: dict[str, Any]
    call: ToolCall
    text: str
    tokens: int


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


def _user_text(msg: dict[str, Any]) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c
    return "\n".join(b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text")


def collect_results(body: dict[str, Any]) -> list[_Result]:
    uses: dict[str, tuple[str, dict]] = {}
    out: list[_Result] = []
    for i, m in enumerate(body.get("messages") or []):
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                uses[b.get("id", "")] = (b.get("name", ""), b.get("input") or {})
            elif b.get("type") == "tool_result":
                tid = b.get("tool_use_id", "")
                name, args = uses.get(tid, ("unknown", {}))
                text = _content_text(b.get("content"))
                call = ToolCall(name, args, tid, classify_tool(name))
                out.append(_Result(i, b, call, text, estimate_tokens(text)))
    return out


@register
class Masking(PrismModule):
    name = "m2_masking"
    requires = frozenset({Capability.REQUEST_REWRITE})
    defaults = {
        "variant": "relevance",  # relevance | recency
        "context_window": 200_000,
        "trigger": 0.75,
        "target": 0.50,
        "keep_recent": 10,  # recency: outputs never masked (M)
        "protect_recent": 3,  # relevance: newest outputs never masked
        "min_tokens": 200,
        "expand_hint": True,  # False for harnesses without prism_expand (proxy-only)
    }

    def placeholder(self, r: _Result, ref: str) -> str:
        desc = describe_call(ToolResult(r.call, ""))
        how = (f'Retrieve it with prism_expand(ref="{ref}").' if self.expand_hint
               else "Re-run the tool if you need it again.")
        return f"[Prism: earlier output of {desc} (~{r.tokens:,} tokens) was hidden to save context. {how}]"

    def on_request(self, req: ModelRequest, s: Session) -> ModelRequest | None:
        body = req.body
        results = collect_results(body)
        if not results:
            return None
        masks = s.store.ledger_all(s.run_id, LEDGER_MASK)
        changed = False
        for r in results:
            ph = masks.get(r.call.call_id)
            if ph is not None and r.block.get("content") != ph:
                r.block["content"] = ph
                changed = True
        scale = float(req.meta.get("token_scale", 1.0))
        est = estimate_tokens(json.dumps(body, ensure_ascii=False)) * scale
        window = self.context_window
        if est < self.trigger * window:
            return req if changed else None

        unmasked = [r for r in results if r.call.call_id not in masks and r.tokens >= self.min_tokens]
        order = self._order(unmasked, results, body, s)
        goal = self.target * window
        new: list[tuple[_Result, str, int]] = []
        for r in order:
            if est <= goal:
                break
            ref = make_ref(s.run_id, r.call.call_id, self.name)
            ph = self.placeholder(r, ref)
            s.store.put_artifact(ref, s.run_id, self.name, source_key(r.call), r.text)
            s.store.ledger_put(s.run_id, LEDGER_MASK, r.call.call_id, ph)
            saved = (r.tokens - estimate_tokens(ph)) * scale
            est -= saved
            r.block["content"] = ph
            new.append((r, ref, int(saved)))
        if new:
            first = min(r.msg_idx for r, _, _ in new)
            after_k = estimate_tokens(json.dumps(body["messages"][first:], ensure_ascii=False)) * scale
            s.log("mask_run", self.name, variant=self.variant, masked=[r.call.call_id for r, _, _ in new],
                  refs=[ref for _, ref, _ in new], tokens_saved=sum(t for _, _, t in new),
                  est_after=int(est), first_masked_msg=first, tokens_after_k=int(after_k),
                  window=window)
            changed = True
        elif est >= self.trigger * window:
            s.log("mask_exhausted", self.name, est=int(est), window=window)
        return req if changed else None

    def _order(self, cands: list[_Result], all_results: list[_Result], body: dict[str, Any],
               s: Session) -> list[_Result]:
        if self.variant == "recency":
            protected = {r.call.call_id for r in all_results[-self.keep_recent:]}
            return [r for r in cands if r.call.call_id not in protected]
        if self.variant != "relevance":
            raise ValueError(f"m2_masking: unknown variant {self.variant!r}")

        protected = {r.call.call_id for r in all_results[-self.protect_recent:]}
        protected |= set(s.store.ledger_all(s.run_id, LEDGER_POINTER))
        # Working set: the latest read of every file the agent has edited.
        edited = {str(r.call.args.get("file_path") or r.call.args.get("path"))
                  for r in all_results if r.call.kind == "write"}
        latest_by_source: dict[str, str] = {}
        for r in all_results:
            latest_by_source[source_key(r.call)] = r.call.call_id
        for r in all_results:
            path = str(r.call.args.get("file_path") or r.call.args.get("path"))
            if r.call.kind == "read" and path in edited and latest_by_source[source_key(r.call)] == r.call.call_id:
                protected.add(r.call.call_id)
        pool = [r for r in cands if r.call.call_id not in protected]
        if not pool:
            return []
        msgs = body.get("messages") or []
        query = s.task_query() or (_user_text(msgs[0]) if msgs else "")
        scores = BM25([r.text for r in pool]).score(query) if query else [0.0] * len(pool)

        def key(i: int) -> tuple:
            r = pool[i]
            superseded = latest_by_source[source_key(r.call)] != r.call.call_id
            return (0 if superseded else 1, scores[i], -r.tokens, r.msg_idx)

        return [pool[i] for i in sorted(range(len(pool)), key=key)]
