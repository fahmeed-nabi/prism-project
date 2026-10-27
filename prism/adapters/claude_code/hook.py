"""Claude Code adapter: PreToolUse / PostToolUse / PostToolUseFailure command hook.

Claude Code runs ``python -m prism.adapters.claude_code.hook`` for every tool event, passing the
event as JSON on stdin. The adapter translates it to Prism types, runs the tool-layer modules, and
translates the decision back:

  PreToolUse          SHORT_CIRCUIT -> permissionDecision "deny" + reason (the cached answer)
                      REWRITE_ARGS  -> updatedInput
  PostToolUse         new text      -> updatedToolOutput in the tool's native output schema
  PostToolUseFailure  logged only: Claude Code lets this event add context, never replace the error

Built-in tool output shapes (observed on Claude Code 2.1.274):
  Bash  {stdout, stderr, interrupted, isImage, noOutputExpected[, persistedOutputPath,
        persistedOutputSize]}
  Read  {type: "text", file: {filePath, content, numLines, startLine, totalLines}}
  Grep  {mode, numFiles, filenames, content, numLines, totalLines}
  Glob  {filenames, durationMs, numFiles, truncated, ...}   (not rewritten)
  MCP   list of content blocks, or a string

Native offloading: Bash output above ~30K chars is saved by Claude Code to
``~/.claude/projects/.../tool-results/<id>`` and the model sees a ~2KB ``<persisted-output>``
preview; ``stdout`` in the hook payload is truncated to 30K chars. The adapter therefore reads the
full output from ``persistedOutputPath``, and drops the persisted fields when it rewrites (otherwise
Claude Code keeps rendering its own preview). Later reads of a tool-results file are the native
mechanism's recovery debt and are logged as ``native_expand``.

Failed Bash commands: a non-zero exit (failing tests, grep without matches) is a tool *failure*,
whose output no hook can replace. When tool-output modules are active (``wrap_bash = "auto"``),
the adapter appends an exit-code echo to Bash commands so the shell succeeds, PostToolUse fires,
and the model still sees ``[exit code: N]``, which is kept outside of what modules may compress.

The hook never fails the agent: any error is logged and the event passes through unchanged.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from prism.adapters.base import CLAUDE_CODE
from prism.core.native import reads_back, record_persisted
from prism.core.runtime import Runtime, source_key
from prism.core.session import Session
from prism.core.text import estimate_tokens
from prism.core.types import DecisionKind, ToolCall, ToolResult, classify_tool

PERSISTED_KEYS = ("persistedOutputPath", "persistedOutputSize")
NATIVE_PREVIEW_TOKENS = 575  # the ~2KB <persisted-output> preview plus the file path (chars/4)
_NATIVE_RESULTS_RE = re.compile(r"[\\/]tool-results[\\/]")
WRAP_SUFFIX = '\n__prism_rc=$?; echo "[exit code: $__prism_rc]"'
_EXIT_LINE_RE = re.compile(r"\n?\[exit code: (-?\d+)\]\s*$")


def wrap(cmd: str) -> str:
    return cmd if cmd.endswith(WRAP_SUFFIX) else cmd + WRAP_SUFFIX


def unwrap(cmd: str) -> str:
    return cmd.removesuffix(WRAP_SUFFIX)


def split_exit_line(text: str) -> tuple[str, str]:
    """Separate the wrapper's trailing ``[exit code: N]`` line from the command output."""
    m = _EXIT_LINE_RE.search(text)
    return (text[: m.start()], f"[exit code: {m.group(1)}]") if m else (text, "")


def wrap_enabled(rt: Runtime) -> bool:
    opt = rt.session.config.adapter_option(CLAUDE_CODE.name, "wrap_bash", "auto")
    return bool(rt.modules) if opt == "auto" else bool(opt)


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
        persisted = resp.get("persistedOutputPath")
        if persisted and Path(persisted).is_file():
            return Path(persisted).read_text(encoding="utf-8", errors="replace")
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
        for k in PERSISTED_KEYS:
            out.pop(k, None)
    elif tool == "Read":
        n = text.count("\n") + 1
        out["file"].update(content=text, numLines=n, startLine=1, totalLines=n)
    elif tool == "Grep":
        out["content"] = text
        out["numLines"] = text.count("\n") + 1
    return out


def _pre(rt: Runtime, call: ToolCall) -> dict[str, Any] | None:
    s = rt.session
    s.log("tool_call", "", tool=call.tool, call_id=call.call_id, tool_kind=call.kind,
          target=call.target(), source=source_key(call))
    if reads_back(s, call, _NATIVE_RESULTS_RE):
        s.log("native_expand", "native_persist", tool=call.tool, call_id=call.call_id)
    d = rt.on_tool_call(call)
    if d is not None and d.kind == DecisionKind.SHORT_CIRCUIT:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": "deny",
                                       "permissionDecisionReason": d.result_text}}
    args = d.args if d is not None and d.kind == DecisionKind.REWRITE_ARGS else None
    if call.tool == "Bash" and wrap_enabled(rt) and not call.args.get("run_in_background"):
        args = dict(args or call.args)
        args["command"] = wrap(str(args.get("command", "")))
    if args is None:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": args}}


def _post(rt: Runtime, call: ToolCall, resp: Any) -> dict[str, Any] | None:
    s = rt.session
    text = to_text(call.tool, resp)
    persisted = isinstance(resp, dict) and bool(resp.get("persistedOutputPath"))
    s.log("tool_result", "", tool=call.tool, call_id=call.call_id, tool_kind=call.kind,
          tokens=estimate_tokens(text) if text is not None else None, native_persisted=persisted)
    if text is None:
        return None
    body, exit_line = split_exit_line(text) if call.tool == "Bash" else (text, "")
    meta: dict[str, Any] = {}
    if persisted:
        record_persisted(s, str(resp["persistedOutputPath"]), call.call_id)
        meta["native_visible_tokens"] = NATIVE_PREVIEW_TOKENS
    if reads_back(s, call, _NATIVE_RESULTS_RE):
        meta["native_readback"] = True
    out = rt.on_tool_result(ToolResult(call, body, raw=resp, meta=meta))
    if out is None or out.text == body:
        return None  # untouched: Claude Code shows its own rendering (incl. native preview)
    new_text = out.text + ("\n" + exit_line if exit_line else "")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                   "updatedToolOutput": from_text(call.tool, resp, new_text)}}


def handle(payload: dict[str, Any], session: Session | None = None) -> dict[str, Any] | None:
    event = payload.get("hook_event_name")
    tool = payload.get("tool_name", "")
    s = session or Session.from_env(harness=CLAUDE_CODE.name, workspace=payload.get("cwd"),
                                    transcript_path=payload.get("transcript_path"))
    rt = Runtime.build(s, CLAUDE_CODE.capabilities, layer="tool")
    args = dict(payload.get("tool_input") or {})
    if tool == "Bash" and isinstance(args.get("command"), str):
        args["command"] = unwrap(args["command"])  # modules see the agent's own command
    call = ToolCall(tool, args, payload.get("tool_use_id", ""), classify_tool(tool))

    if event == "PreToolUse":
        return _pre(rt, call)
    if event == "PostToolUse":
        return _post(rt, call, payload.get("tool_response"))
    if event == "PostToolUseFailure":
        err = str(payload.get("error", ""))
        s.log("tool_result", "", tool=tool, call_id=call.call_id, tool_kind=call.kind,
              tokens=estimate_tokens(err), failed=True, rewritable=False)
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
