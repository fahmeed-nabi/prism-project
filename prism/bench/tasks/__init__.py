"""PrismBench tasks: checkable outcomes, deliberately tool-output-heavy (plan §7.1)."""

from prism.bench.tasks.api_changes import APIChanges
from prism.bench.tasks.base import Check, Task
from prism.bench.tasks.bug_fix import BugFix
from prism.bench.tasks.data_analysis import DataAnalysis
from prism.bench.tasks.diff_review import DiffReview
from prism.bench.tasks.doc_qa import DocQA
from prism.bench.tasks.lock_leak import LockLeak
from prism.bench.tasks.log_triage import LogTriage
from prism.bench.tasks.many_tool import ManyTool
from prism.bench.tasks.repo_qa import RepoQA
from prism.bench.tasks.sla_credit import SLACredit
from prism.bench.tasks.suite_fix import SuiteFix
from prism.bench.tasks.swe import swe_tasks
from prism.bench.tasks.swe_read import reading_tasks

TASKS: dict[str, type[Task]] = {t.id: t for t in (LogTriage, DataAnalysis, RepoQA, BugFix, ManyTool,
                                                  SuiteFix, DocQA, DiffReview,
                                                  # a second task per content class (Planner LOTO)
                                                  LockLeak, SLACredit, APIChanges)}
SYNTHETIC = tuple(TASKS)  # generated workspaces; the rest are real repositories (SWE-bench)
TASKS.update(swe_tasks())  # swe_<id>: fix the issue
TASKS.update(reading_tasks())  # swe_locate_<id>, swe_review_<id>: find the fix, review the fix

__all__ = ["SYNTHETIC", "TASKS", "Check", "Task"]
