"""Backfill ``tool_call`` targets and sources from Claude Code transcripts.

Runs before 2026-10-21 logged a tool call's name and id but not what it acted on, so re-reads of
an output the Planner *left alone* could not be counted (F25). Claude Code keeps every run's
transcript (``~/.claude/projects/<cwd slug>/<session>.jsonl``), whose ``tool_use`` blocks carry
the call id and input: the same fields the adapter logs today. ``backfill`` fills ``target`` and
``source`` into each run's ``tool_call`` events from them, so ``prism planner calibrate`` sees
every run the same way.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from prism.adapters.claude_code.hook import unwrap
from prism.core.runtime import source_key
from prism.core.store import Store
from prism.core.types import ToolCall, classify_tool

PROJECTS = Path.home() / ".claude" / "projects"


def slug(text: str) -> str:
    """Claude Code names a project folder after its cwd, with every other character as ``-``."""
    return re.sub(r"[^A-Za-z0-9]", "-", text)


def tool_uses(transcript: Path) -> dict[str, tuple[str, dict[str, Any]]]:
    """``{tool_use id: (tool name, input)}`` from one transcript."""
    out: dict[str, tuple[str, dict[str, Any]]] = {}
    with open(transcript, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("type") != "assistant":
                continue
            content = (entry.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id"):
                    out[block["id"]] = (str(block.get("name", "")), dict(block.get("input") or {}))
    return out


def transcripts_for(run_id: str, projects: Path = PROJECTS) -> list[Path]:
    """The run's transcripts: the project folder named after its work dir holds one
    ``<session>.jsonl`` per session, and the subagents' transcripts under ``<session>/``. The
    hook logs a subagent's tool calls under the same run, so they are matched too."""
    if not projects.is_dir():
        return []
    key = slug(run_id)
    return sorted(p for d in projects.iterdir() if d.is_dir() and key in d.name
                  for p in d.rglob("*.jsonl"))


def backfill(store: Store, projects: Path = PROJECTS, run_ids: list[str] | None = None) -> dict[str, int]:
    """Fill ``target`` and ``source`` into ``tool_call`` events that lack them. Returns counts."""
    counts = {"runs": 0, "events": 0, "filled": 0, "no_transcript": 0, "unmatched": 0}
    rows = store._conn().execute("SELECT run_id FROM runs ORDER BY rowid").fetchall()
    for (run_id,) in rows:
        if run_ids and run_id not in run_ids:
            continue
        events = [e for e in store.events(run_id, "tool_call") if not e["data"].get("source")]
        if not events:
            continue
        counts["runs"] += 1
        counts["events"] += len(events)
        uses: dict[str, tuple[str, dict[str, Any]]] = {}
        for t in transcripts_for(run_id, projects):
            uses.update(tool_uses(t))
        if not uses:
            counts["no_transcript"] += 1
            continue
        for e in events:
            hit = uses.get(e["data"].get("call_id", ""))
            if hit is None:
                counts["unmatched"] += 1
                continue
            name, args = hit
            if isinstance(args.get("command"), str):
                args["command"] = unwrap(args["command"])
            call = ToolCall(name, args, e["data"].get("call_id", ""), classify_tool(name))
            store.update_event(e["id"], {**e["data"], "target": call.target(),
                                         "source": source_key(call)})
            counts["filled"] += 1
    return counts
