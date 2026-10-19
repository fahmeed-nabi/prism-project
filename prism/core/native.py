"""Harness-native offloading, seen the same way from every adapter.

Claude Code and Pi both save a large output to a file and show the model only a preview. A later
call that names such a file is the agent reading the output back: the native mechanism's recovery
debt (logged as ``native_expand``), and a signal that the agent wants the full content, which the
Planner prices as its own content class (``readback``). Adapters record each persisted path; a
harness can also pass a pattern for files it persists outside Prism's view (Claude Code subagents).
"""

from __future__ import annotations

import os
import re

from prism.core.session import Session
from prism.core.types import ToolCall

LEDGER_PERSISTED = "native_persisted"


def _norm(text: str) -> str:
    return os.path.normcase(text).replace("\\", "/")


def record_persisted(s: Session, path: str, call_id: str) -> None:
    s.store.ledger_put(s.run_id, LEDGER_PERSISTED, _norm(path), call_id)


def reads_back(s: Session, call: ToolCall, pattern: re.Pattern[str] | None = None) -> bool:
    """Does this call name an output the harness persisted earlier in the run?"""
    values = [v for v in call.args.values() if isinstance(v, str)]
    if pattern is not None and any(pattern.search(v) for v in values):
        return True
    known = s.store.ledger_all(s.run_id, LEDGER_PERSISTED)
    return any(path in _norm(v) for v in values for path in known)
