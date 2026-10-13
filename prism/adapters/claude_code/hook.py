"""Claude Code adapter: PreToolUse / PostToolUse command hook.

Claude Code runs ``python -m prism.adapters.claude_code.hook`` for every tool event, passing the
event as JSON on stdin. The adapter translates it to Prism types, runs the tool-layer modules, and
translates the decision back:

  PreToolUse   SHORT_CIRCUIT -> permissionDecision "deny" + reason (the cached answer)
               REWRITE_ARGS  -> updatedInput
  PostToolUse  new text      -> updatedToolOutput in the tool's native output schema

Built-in tool output shapes (observed on Claude Code 2.1.274):
  Bash  {stdout, stderr, interrupted, isImage, noOutputExpected}
  Read  {type: "text", file: {filePath, content, numLines, startLine, totalLines}}
  Grep  {mode, numFiles, filenames, content, numLines, totalLines}
  Glob  {filenames, durationMs, numFiles, truncated, ...}   (not rewritten)
  MCP   list of content blocks, or a string

The hook never fails the agent: any error is logged and the event passes through unchanged.
"""

from __future__ import annotations

import copy
import json
import sys
import time
from typing import Any

from prism.adapters.base import CLAUDE_CODE
from prism.core.runtime import Runtime
from prism.core.session import Session
from prism.core.text import estimate_tokens
from prism.core.types import DecisionKind, ToolCall, ToolResult, classify_tool


def to_text(tool: str, resp: Any) -> str | None:
    """Native tool_response -> the text the model would see. None = not rewritable."""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, list):
        return "\n".join(b.get("text", "") for b in resp if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(resp, dict):
        return None
    if tool == "Bash" and "stdout" in resp:
        if resp.get("isImage"):
            return None
        err = resp.get("stderr") or ""
        return resp.get("stdout", "") + (("\n" + err) if err else "")
    if tool == "Read" and isinstance(resp.get("file"), dict) and resp.get("type") == "text":
        return resp["file"].get("content", "")
    if tool == "Grep" and isinstance(resp.get("content"), str):
        return resp["content"]
    return None


def from_text(tool: str, resp: Any, text: str) -> Any:
    """Write new text back into the tool's native output shape."""
    if isinstance(resp, str):
        return text
    if isinstance(resp, list):
        return [{"type": "text", "text": text}]
    out = copy.deepcopy(resp)
    if tool == "Bash":
        out["stdout"], out["stderr"] = text, ""
    elif tool == "Read":
        n = text.count("\n") + 1
        out["file"].update(content=text, numLines=n, startLine=1, totalLines=n)
    elif tool == "Grep":
        out["content"] = text
        out["numLines"] = text.count("\n") + 1
    return out


def handle(payload: dict[str, Any], session: Session | None = None) -> dict[str, Any] | None:
    event = payload.get("hook_event_name")
    tool = payload.get("tool_name", "")
    s = session or Session.from_env(harness=CLAUDE_CODE.name, workspace=payload.get("cwd"),
                                    transcript_path=payload.get("transcript_path"))
    rt = Runtime.build(s, CLAUDE_CODE.capabilities, layer="tool")
    call = ToolCall(tool, payload.get("tool_input") or {}, payload.get("tool_use_id", ""),
                    classify_tool(tool))

    if event == "PreToolUse":
        s.log("tool_call", "", tool=tool, call_id=call.call_id, tool_kind=call.kind)
        d = rt.on_tool_call(call)
        if d is None:
            return None
        if d.kind == DecisionKind.SHORT_CIRCUIT:
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                           "permissionDecision": "deny",
                                           "permissionDecisionReason": d.result_text}}
        if d.kind == DecisionKind.REWRITE_ARGS:
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": d.args}}
        return None

    if event == "PostToolUse":
        resp = payload.get("tool_response")
        text = to_text(tool, resp)
        s.log("tool_result", "", tool=tool, call_id=call.call_id, tool_kind=call.kind,
              tokens=estimate_tokens(text) if text is not None else None)
        if text is None:
            return None
        out = rt.on_tool_result(ToolResult(call, text, raw=resp))
        if out is None or out.text == text:
            return None
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                       "updatedToolOutput": from_text(tool, resp, out.text)}}
    return None


def main() -> int:
    t0 = time.monotonic()
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    s = None
    try:
        payload = json.loads(raw)
        s = Session.from_env(harness=CLAUDE_CODE.name, workspace=payload.get("cwd"),
                             transcript_path=payload.get("transcript_path"))
        out = handle(payload, s)
        s.log("hook_overhead", "", event=payload.get("hook_event_name"),
              ms=(time.monotonic() - t0) * 1000)
    except Exception as e:  # noqa: BLE001 - the hook must never break the agent
        if s is not None:
            s.log("adapter_error", "", adapter=CLAUDE_CODE.name, error=repr(e))
        return 0
    if out:
        sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
