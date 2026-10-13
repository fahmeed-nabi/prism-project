"""Per-run context handed to every module hook."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prism.core.config import PrismConfig
from prism.core.store import Store


@dataclass
class Session:
    run_id: str
    store: Store
    config: PrismConfig = field(default_factory=PrismConfig)
    workspace: str = "."
    harness: str = ""
    transcript_path: str | None = None
    _task_query: str | None = None
    capabilities: frozenset = frozenset()  # set by Runtime.build; lets modules gate optional paths

    @classmethod
    def from_env(cls, harness: str = "", workspace: str | None = None,
                 transcript_path: str | None = None, run_id: str | None = None) -> Session:
        """Hooks and MCP servers are spawned by the harness and find their run via env vars
        that the bench runner (or the user) sets on the harness process."""
        cfg = PrismConfig.load()
        db = os.environ.get("PRISM_DB", cfg.db)
        return cls(run_id=run_id or os.environ.get("PRISM_RUN_ID", "default"), store=Store(db),
                   config=cfg, workspace=workspace or os.getcwd(), harness=harness,
                   transcript_path=transcript_path, _task_query=os.environ.get("PRISM_TASK"))

    def log(self, kind: str, module: str = "", **data: Any) -> None:
        self.store.log_event(self.run_id, kind, module, **data)

    def task_query(self) -> str:
        """Text describing what the agent is working on, used as the BM25 query for relevance.

        Source order: explicit PRISM_TASK, else the latest user prompt in the harness transcript.
        """
        if self._task_query is None:
            self._task_query = _last_user_prompt(self.transcript_path) or ""
        return self._task_query


def _last_user_prompt(path: str | None) -> str | None:
    """Claude Code transcripts are JSONL; take the last user entry whose content is plain text."""
    if not path or not Path(path).exists():
        return None
    last = None
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = entry.get("message") or {}
                if entry.get("type") != "user" or msg.get("role") != "user":
                    continue
                content = msg.get("content")
                if isinstance(content, str):
                    last = content
                elif isinstance(content, list):
                    texts = [b.get("text", "") for b in content if b.get("type") == "text"]
                    if texts:
                        last = "\n".join(texts)
    except OSError:
        return None
    return last
