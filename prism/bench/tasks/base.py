"""Task interface for PrismBench: deterministic initial state + an outcome checker."""

from __future__ import annotations

import hashlib
import os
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
    kind: str = ""  # tags the workload: log | data | repo_qa | bugfix
    seed: int = 1234

    @property
    def prompt(self) -> str:
        raise NotImplementedError

    def setup(self, work: Path) -> None:
        raise NotImplementedError

    def check(self, work: Path, final_text: str) -> Check:
        raise NotImplementedError

    def dry_run_steps(self, work: Path) -> list[dict[str, Any]]:
        """A plausible scripted trajectory for the offline mock (pipeline validation only)."""
        return [{"text": "done"}]

    @staticmethod
    def read_answer(work: Path, final_text: str) -> str:
        p = work / ANSWER_FILE
        return p.read_text(encoding="utf-8", errors="replace").strip() if p.exists() else final_text.strip()


def state_digest(root: Path) -> str:
    """Content hash of a task's initial workspace (recorded per run for reproducibility)."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            p = Path(dirpath, name)
            h.update(p.relative_to(root).as_posix().encode() + b"\0")
            h.update(p.read_bytes())
    return h.hexdigest()[:16]
