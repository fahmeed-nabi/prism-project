"""Pi adapter, Python side: a one-shot stdio bridge invoked by the Pi extension (prism.ts).

Protocol (one JSON object in, one out):

  in   {"event": "tool_call", "tool", "call_id", "input", "cwd"}
  out  {} | {"block": true, "reason": str} | {"input": {...}}

  in   {"event": "tool_result", "tool", "call_id", "input", "text", "is_error",
        "full_output_path", "cwd"}
  out  {} | {"text": str}

  in   {"event": "expand", "ref", "lines"?, "query"?}
  out  {"text": str}

Pi differs from Claude Code in two ways that matter to Prism (plan RQ5):
  * ``tool_result`` fires for failed calls too (``isError``), and can patch them — no exit-code
    wrapper is needed.
  * Built-in tools truncate at 50KB / 2000 lines and expose the full output via
    ``details.fullOutputPath`` (bash), which the bridge reads so modules see the whole output.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from prism.adapters.base import PI
from prism.core.expand import expand
from prism.core.native import reads_back, record_persisted
from prism.core.runtime import Runtime, source_key
from prism.core.session import Session
from prism.core.text import estimate_tokens
from prism.core.types import DecisionKind, ToolCall, ToolResult, classify_tool

_NOTICE_RE = re.compile(r"\[Showing lines \d+-\d+ of \d+\. Full output: (.+?)\]")


def _notice_path(text: str) -> str | None:
    m = _NOTICE_RE.search(text)
    return m.group(1).strip() if m else None


def handle(msg: dict[str, Any], session: Session | None = None) -> dict[str, Any]:
    event = msg.get("event")
    s = session or Session.from_env(harness=PI.name, workspace=msg.get("cwd"))
    if event == "expand":
        return {"text": expand(s, str(msg.get("ref", "")), msg.get("lines"), msg.get("query"))}

    tool = str(msg.get("tool", ""))
    call = ToolCall(tool, dict(msg.get("input") or {}), str(msg.get("call_id", "")),
                    classify_tool(tool))
    rt = Runtime.build(s, PI.capabilities, layer="tool")

    if event == "tool_call":
        s.log("tool_call", "", tool=tool, call_id=call.call_id, tool_kind=call.kind,
              target=call.target(), source=source_key(call))
        if reads_back(s, call):
            s.log("native_expand", "native_persist", tool=tool, call_id=call.call_id)
        d = rt.on_tool_call(call)
        if d is None:
            return {}
        if d.kind == DecisionKind.SHORT_CIRCUIT:
            return {"block": True, "reason": d.result_text}
        if d.kind == DecisionKind.REWRITE_ARGS and d.args is not None:
            return {"input": d.args}
        return {}

    if event == "tool_result":
        text = str(msg.get("text") or "")
        # Error results carry no `details`; the truncation notice still names the full file.
        full = msg.get("full_output_path") or _notice_path(text)
        native = bool(full)
        if full and Path(full).is_file():
            text = Path(full).read_text(encoding="utf-8", errors="replace")
        is_error = bool(msg.get("is_error"))
        s.log("tool_result", "", tool=tool, call_id=call.call_id, tool_kind=call.kind,
              tokens=estimate_tokens(text), native_persisted=native, failed=is_error)
        meta: dict[str, Any] = {"native_readback": True} if reads_back(s, call) else {}
        if full:
            record_persisted(s, str(full), call.call_id)
        out = rt.on_tool_result(ToolResult(call, text, is_error, meta=meta))
        if out is None or out.text == text:
            return {}
        return {"text": out.text}
    return {}


def main() -> int:
    t0 = time.monotonic()
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    s = None
    out: dict[str, Any] = {}
    try:
        msg = json.loads(raw)
        s = Session.from_env(harness=PI.name, workspace=msg.get("cwd"))
        out = handle(msg, s)
        s.log("hook_overhead", "", event=msg.get("event"), ms=(time.monotonic() - t0) * 1000)
    except Exception as e:  # noqa: BLE001 - the bridge must never break the agent
        if s is not None:
            s.log("adapter_error", "", adapter=PI.name, error=repr(e))
    sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
