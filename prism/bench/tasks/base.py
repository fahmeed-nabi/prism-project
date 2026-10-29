"""Task interface for PrismBench: deterministic initial state + an outcome checker."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ANSWER_FILE = "answer.txt"


@dataclass
class Check:
    success: bool
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class Task:
    """Subclasses generate their workspace from a fixed seed so every condition and repetition
    starts from byte-identical state (paired design)."""

    id: str = ""
    kind: str = ""  # tags the workload: log | data | repo_qa | bugfix | doc | diff
    seed: int = 1234

    @property
    def prompt(self) -> str:
        raise NotImplementedError

    def setup(self, work: Path) -> None:
        raise NotImplementedError

    def check(self, work: Path, final_text: str) -> Check:
        raise NotImplementedError

    harnesses: tuple[str, ...] = ("claude_code", "pi")

    def environment(self, work: Path) -> dict[str, str]:
        """Extra environment for the harness process (e.g. a task-specific virtualenv on PATH)."""
        return {}

    def mcp_servers(self) -> list[dict[str, Any]]:
        """MCP servers the task needs attached ({name, command, args})."""
        return []

    def dry_run_steps(self, work: Path) -> list[dict[str, Any]]:
        """A plausible scripted trajectory for the offline mock (pipeline validation only)."""
        return [{"text": "done"}]

    def dry_run_policy(self, work: Path) -> Callable[[dict[str, Any]], dict[str, Any]] | None:
        """Override when the scripted trajectory must react to the request (e.g. which tools are
        offered); None means use ``dry_run_steps``."""
        return None

    @staticmethod
    def read_answer(work: Path, final_text: str) -> str:
        p = work / ANSWER_FILE
        return p.read_text(encoding="utf-8", errors="replace").strip() if p.exists() else final_text.strip()


def state_digest(root: Path) -> str:
    """Content hash of a task's initial workspace (recorded per run for reproducibility).
    ``.git`` is skipped (its index holds timestamps); a repo's state is its committed content."""
    h = hashlib.sha256()
    root = long_path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(n for n in filenames if n != ".git"):  # a worktree's .git is a file
            p = Path(dirpath, name)
            h.update(p.relative_to(root).as_posix().encode() + b"\0")
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def long_path(path: Path) -> Path:
    """Windows: the extended-length form, so files deeper than the 260-character limit (a real
    repository's test trees under a run directory) can still be read."""
    s = os.path.abspath(path)
    return Path(s if os.name != "nt" or s.startswith("\\\\?\\") else "\\\\?\\" + s)
