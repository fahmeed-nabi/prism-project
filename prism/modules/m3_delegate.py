"""M3 — cheaper-model delegation (plan §4 M3).

A large tool output is read by a cheap worker model in a separate context; the main model sees
the worker's report plus a ``prism_expand`` ref to the original. The worker's call goes through the
gateway (header ``x-prism-role: worker``), so its cost is part of the run's total.

Variants:
  lines       shunt-style baseline: any read of >= ``min_lines`` lines is delegated
  task_class  delegate by content class, not size alone: bulk comprehension (data, logs, docs,
              large search results) goes to the worker; source-code reads, files the agent has
              edited, test/build output (debugging) and failed calls never do

Quality cost (what shunt acknowledged but did not measure): a delegated output that the agent
later expands or re-reads is recovery debt, attributed to this module.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import PurePath

from prism.core.module import PrismModule, register
from prism.core.runtime import source_key
from prism.core.session import Session
from prism.core.store import make_ref
from prism.core.text import estimate_tokens
from prism.core.types import Capability, ToolCall, ToolResult
from prism.modules.m4_offload import describe_call

LEDGER_EDITED = "m3_edited"
CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cc", ".cpp", ".h",
            ".hpp", ".rb", ".php", ".cs", ".kt", ".swift", ".scala", ".m", ".sh"}
_TEST_OR_BUILD = re.compile(
    r"\b(pytest|unittest|tox|nox|npm\s+(run\s+)?test|yarn\s+test|pnpm\s+test|jest|vitest|mocha|"
    r"cargo\s+(test|build|check)|go\s+(test|build|vet)|make|cmake|mvn|gradle|tsc|eslint|ruff|mypy)\b")
_PATH_IN_CMD = re.compile(r"[\w./\\-]+\.[A-Za-z0-9]{1,5}\b")

WORKER_SYSTEM = (
    "You read tool output on behalf of a coding agent and report what matters for its task. "
    "Be faithful: copy identifiers, numbers, error messages and relevant lines verbatim, with their "
    "line numbers. Never invent content. If the output may hold more relevant detail than you "
    "report, say so explicitly.")


def _path_of(call: ToolCall) -> str:
    a = call.args
    p = a.get("file_path") or a.get("path")
    if p:
        return str(p)
    if call.kind == "shell":
        m = _PATH_IN_CMD.findall(str(a.get("command", "")))
        return m[-1] if m else ""
    return ""


def content_class(call: ToolCall, text: str) -> str:
    """code | test_output | data | log | doc | search | other"""
    if call.kind == "shell" and _TEST_OR_BUILD.search(str(call.args.get("command", ""))):
        return "test_output"
    if call.kind == "search":
        return "search"
    ext = PurePath(_path_of(call)).suffix.lower()
    if ext in CODE_EXT:
        return "code"
    if ext in {".json", ".csv", ".tsv", ".jsonl", ".parquet", ".xml", ".yaml", ".yml"}:
        return "data"
    if ext in {".log", ".out"}:
        return "log"
    if ext in {".md", ".rst", ".txt", ".html"}:
        return "doc"
    head = text.lstrip()[:1]
    if head in "[{":
        return "data"
    if call.kind == "shell" and re.search(r"\b(grep|rg|find|ls)\b", str(call.args.get("command", ""))):
        return "search"
    return "other"


@register
class Delegate(PrismModule):
    name = "m3_delegate"
    requires = frozenset({Capability.TOOL_OUTPUT_REWRITE})
    defaults = {
        "variant": "task_class",  # task_class | lines
        "min_lines": 350,  # shunt's fixed threshold (baseline)
        "threshold_tokens": 3000,  # task_class: only large outputs are worth a worker call
        "delegate_classes": ["data", "log", "doc", "search"],
        "worker_model": "claude-haiku-5-5",
        "effort": "low",
        "max_summary_tokens": 2000,
        "max_input_tokens": 300_000,
        "timeout_s": 90,
        "worker_base_url": "",  # default: the run's gateway (PRISM_GATEWAY_URL / ANTHROPIC_BASE_URL)
    }

    def on_tool_call(self, call: ToolCall, s: Session) -> None:
        if call.kind == "write" and _path_of(call):
            s.store.ledger_put(s.run_id, LEDGER_EDITED, os.path.normcase(_path_of(call)), call.call_id)

    def decide(self, res: ToolResult, s: Session) -> tuple[bool, str]:
        call, text = res.call, res.text
        lines = text.count("\n") + 1
        if res.is_error:
            return False, "failed call (debugging)"
        if self.variant == "lines":
            return (call.kind == "read" and lines >= self.min_lines), f"{lines} lines"
        if self.variant != "task_class":
            raise ValueError(f"m3_delegate: unknown variant {self.variant!r}")
        if estimate_tokens(text) < self.threshold_tokens:
            return False, "small"
        path = _path_of(call)
        if path and s.store.ledger_get(s.run_id, LEDGER_EDITED, os.path.normcase(path)) is not None:
            return False, "edited file (working set)"
        cls = content_class(call, text)
        return cls in self.delegate_classes, cls

    def _worker(self, s: Session, res: ToolResult, desc: str) -> tuple[str, float]:
        import anthropic

        from prism.gateway.proxy import ROLE_HEADER

        base = (self.worker_base_url or os.environ.get("PRISM_GATEWAY_URL")
                or os.environ.get("ANTHROPIC_BASE_URL") or None)
        client = anthropic.Anthropic(base_url=base, max_retries=1, timeout=self.timeout_s,
                                     default_headers={ROLE_HEADER: "worker"})
        lines = res.text.splitlines()
        numbered = "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines))
        if estimate_tokens(numbered) > self.max_input_tokens:
            numbered = numbered[: self.max_input_tokens * 4] + "\n[... output cut for the worker]"
        task = s.task_query() or "(not stated)"
        prompt = (f"The agent's task:\n{task}\n\nThe agent ran: {desc}\nIts output ({len(lines)} "
                  "lines) is between the markers. Report everything relevant to the task verbatim "
                  "with line numbers, then summarize the rest in a few lines.\n"
                  f"<output>\n{numbered}\n</output>")
        t0 = time.monotonic()
        resp = client.messages.create(
            model=self.worker_model, max_tokens=self.max_summary_tokens, system=WORKER_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": self.effort})
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return text.strip(), (time.monotonic() - t0) * 1000

    def on_tool_result(self, res: ToolResult, s: Session) -> ToolResult | None:
        ok, why = self.decide(res, s)
        if not ok:
            return None
        desc = describe_call(res)
        try:
            report, ms = self._worker(s, res, desc)
        except Exception as e:  # noqa: BLE001 - a worker failure must fall back to the original
            s.log("delegate_error", self.name, call_id=res.call.call_id, error=repr(e))
            return None
        if not report:
            return None
        before = estimate_tokens(res.text)
        ref = make_ref(s.run_id, res.call.call_id, self.name, res.text)
        s.store.put_artifact(ref, s.run_id, self.name, source_key(res.call), res.text)
        text = (f"[Prism: {desc} (~{before:,} tokens) was read by a worker model "
                f"({self.worker_model}); its report follows. Full output: "
                f'prism_expand(ref="{ref}")]\n{report}')
        after = estimate_tokens(text)
        if after >= before:
            return None
        s.log("transform", self.name, variant=self.variant, tool=res.call.tool,
              call_id=res.call.call_id, tokens_before=before, tokens_after=after, ref=ref,
              content_class=why, worker_model=self.worker_model, worker_ms=round(ms, 1))
        return ToolResult(res.call, text, res.is_error, res.raw, {**res.meta, "module": self.name})
