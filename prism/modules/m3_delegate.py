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
# A diff command's output is its own class: a summary of a diff sends the agent back for all of
# it (F36), unlike the shell output it was pooled with as "other". The command decides, not the
# content, so a persisted diff read back from a file keeps its file class and M3's eligibility
# (which never covered raw diff output) does not change.
_DIFF_CMD = re.compile(r"(^|[\s;&|])(git\s+(diff|show|log\s+(-p|--patch))|diff|svn\s+diff|hg\s+diff)\b")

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
    """code | test_output | diff | data | log | doc | search | other"""
    cmd = str(call.args.get("command", "")) if call.kind == "shell" else ""
    if cmd and _TEST_OR_BUILD.search(cmd):
        return "test_output"
    if cmd and _DIFF_CMD.search(cmd):
        return "diff"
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
    planner_role = "transform"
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
        # api: Anthropic SDK with ANTHROPIC_API_KEY. claude_cli: a one-shot `claude -p` that uses
        # the harness login (claude.ai subscription). auto: api when a key is set, else claude_cli.
        "worker_backend": "auto",
        "claude_bin": "claude",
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

    def backend(self) -> str:
        if self.worker_backend == "auto":
            return "api" if os.environ.get("ANTHROPIC_API_KEY") else "claude_cli"
        if self.worker_backend not in ("api", "claude_cli"):
            raise ValueError(f"m3_delegate: unknown worker_backend {self.worker_backend!r}")
        return self.worker_backend

    def eligible(self, res: ToolResult, s: Session) -> bool:
        return self.decide(res, s)[0]

    def _worker(self, s: Session, res: ToolResult, desc: str) -> tuple[str, float]:
        lines = res.text.splitlines()
        numbered = "\n".join(f"{i + 1}: {line}" for i, line in enumerate(lines))
        if estimate_tokens(numbered) > self.max_input_tokens:
            numbered = numbered[: self.max_input_tokens * 4] + "\n[... output cut for the worker]"
        task = s.task_query() or "(not stated)"
        prompt = (f"The agent's task:\n{task}\n\nThe agent ran: {desc}\nIts output ({len(lines)} "
                  "lines) is between the markers. Report everything relevant to the task verbatim "
                  "with line numbers, then summarize the rest in a few lines.\n"
                  f"<output>\n{numbered}\n</output>")
        base = (self.worker_base_url or os.environ.get("PRISM_GATEWAY_URL")
                or os.environ.get("ANTHROPIC_BASE_URL") or None)
        t0 = time.monotonic()
        if self.backend() == "claude_cli":
            text = self._worker_cli(prompt, base)
        else:
            text = self._worker_api(prompt, base)
        return text.strip(), (time.monotonic() - t0) * 1000

    def _worker_api(self, prompt: str, base: str | None) -> str:
        import anthropic

        from prism.gateway.proxy import ROLE_HEADER

        client = anthropic.Anthropic(base_url=base, max_retries=1, timeout=self.timeout_s,
                                     default_headers={ROLE_HEADER: "worker"})
        resp = client.messages.create(
            model=self.worker_model, max_tokens=self.max_summary_tokens, system=WORKER_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": self.effort})
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")

    def _worker_cli(self, prompt: str, base: str | None) -> str:
        """One tool-less turn of Claude Code with Prism's worker system prompt. The prompt goes
        over stdin (outputs exceed the Windows command-line limit); the role header goes through
        ANTHROPIC_CUSTOM_HEADERS so the gateway prices the call as a worker call. ``effort`` and
        ``max_summary_tokens`` are not settable through the CLI."""
        import json
        import subprocess
        import tempfile

        from prism.gateway.proxy import ROLE_HEADER

        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT"))}
        if base:
            env["ANTHROPIC_BASE_URL"] = base
        env["ANTHROPIC_CUSTOM_HEADERS"] = f"{ROLE_HEADER}: worker"
        cmd = [self.claude_bin, "-p", "--output-format", "json", "--model", self.worker_model,
               "--system-prompt", WORKER_SYSTEM, "--tools", "", "--max-turns", "1",
               "--setting-sources", "project,local", "--strict-mcp-config"]
        with tempfile.TemporaryDirectory() as cwd:  # no project settings, hooks or MCP servers
            p = subprocess.run(cmd, input=prompt, cwd=cwd, env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=self.timeout_s,
                               check=False)
        try:
            out = json.loads(p.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError) as e:
            raise RuntimeError(f"worker exited {p.returncode}: {p.stderr[-300:]}") from e
        if out.get("is_error"):
            raise RuntimeError(f"worker error: {str(out.get('result'))[:300]}")
        return str(out.get("result", ""))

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
