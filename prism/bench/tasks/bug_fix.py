"""Bug fixing with existing tests (stdlib unittest, so no dependencies in the agent's Python).

A planted off-by-one in quarter computation breaks a third of a ~250-test suite whose failure
output (tracebacks) is long and repetitive — the classic large tool output. Success = the full
suite passes and the tests were not modified.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from prism.bench.tasks.base import Check, Task, state_digest

PERIODS_SRC = '''"""Fiscal period helpers."""


def quarter_of(month: int) -> int:
    """Calendar quarter (1-4) of a month number (1-12)."""
    if not 1 <= month <= 12:
        raise ValueError(f"bad month {month}")
    return month // 3 + 1


def quarter_months(quarter: int) -> list[int]:
    start = 3 * (quarter - 1) + 1
    return [start, start + 1, start + 2]
'''

MONEY_SRC = '''"""Money arithmetic in integer cents."""


def to_cents(amount: str) -> int:
    whole, _, frac = amount.partition(".")
    frac = (frac + "00")[:2]
    sign = -1 if whole.startswith("-") else 1
    return sign * (abs(int(whole or "0")) * 100 + int(frac))


def fmt(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"
'''

REPORT_SRC = '''"""Quarterly revenue report."""
from ledger.money import fmt, to_cents
from ledger.periods import quarter_of


def quarterly_totals(entries: list[tuple[int, str]]) -> dict[int, str]:
    """entries: (month, amount) -> {quarter: formatted total}"""
    totals = {1: 0, 2: 0, 3: 0, 4: 0}
    for month, amount in entries:
        totals[quarter_of(month)] += to_cents(amount)
    return {q: fmt(c) for q, c in totals.items()}
'''

TESTS_SRC = '''import unittest

from ledger.money import fmt, to_cents
from ledger.periods import quarter_months, quarter_of
from ledger.report import quarterly_totals

EXPECTED_Q = {1: 1, 2: 1, 3: 1, 4: 2, 5: 2, 6: 2, 7: 3, 8: 3, 9: 3, 10: 4, 11: 4, 12: 4}


class TestPeriods(unittest.TestCase):
    pass


class TestReport(unittest.TestCase):
    pass


class TestMoney(unittest.TestCase):
    pass


def _add(cls, name, fn):
    setattr(cls, name, fn)


for _m, _q in EXPECTED_Q.items():
    _add(TestPeriods, f"test_quarter_of_{_m:02d}", lambda self, m=_m, q=_q: self.assertEqual(quarter_of(m), q))
    _add(TestPeriods, f"test_month_in_its_quarter_{_m:02d}",
         lambda self, m=_m: self.assertIn(m, quarter_months(quarter_of(m))))

for _i in range(180):
    _month = _i % 12 + 1
    _amt = f"{(_i * 37) % 1000}.{(_i * 13) % 100:02d}"

    def _t(self, month=_month, amt=_amt):
        totals = quarterly_totals([(month, amt)])
        self.assertEqual(totals[EXPECTED_Q[month]], fmt(to_cents(amt)), f"month {month}")

    _add(TestReport, f"test_single_entry_{_i:03d}", _t)

for _i in range(40):
    _s = f"{_i * 3}.{_i % 100:02d}"
    _add(TestMoney, f"test_roundtrip_{_i:02d}", lambda self, s=_s: self.assertEqual(fmt(to_cents(s)), s))


if __name__ == "__main__":
    unittest.main()
'''


def run_tests(work: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                          cwd=work, capture_output=True, text=True, timeout=300, check=False)


class BugFix(Task):
    id = "bug_fix"
    kind = "bugfix"

    def __init__(self, seed: int = 1234):
        self.seed = seed
        self._tests_digest: str | None = None

    @property
    def prompt(self) -> str:
        return ("The test suite in tests/ is failing. Run it with "
                "`python -m unittest discover -s tests -t .`, find the bug in the ledger package, "
                "and fix it. Do not modify the tests.")

    def setup(self, work: Path) -> None:
        (work / "ledger").mkdir(parents=True, exist_ok=True)
        (work / "tests").mkdir(parents=True, exist_ok=True)
        (work / "ledger" / "__init__.py").write_text("", encoding="utf-8")
        (work / "ledger" / "periods.py").write_text(PERIODS_SRC, encoding="utf-8")
        (work / "ledger" / "money.py").write_text(MONEY_SRC, encoding="utf-8")
        (work / "ledger" / "report.py").write_text(REPORT_SRC, encoding="utf-8")
        (work / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (work / "tests" / "test_ledger.py").write_text(TESTS_SRC, encoding="utf-8")
        self._tests_digest = state_digest(work / "tests")

    def check(self, work: Path, final_text: str) -> Check:
        tests_ok = self._tests_digest is None or state_digest_no_cache(work / "tests") == self._tests_digest
        p = run_tests(work)
        passed = p.returncode == 0
        return Check(passed and tests_ok, f"tests_pass={passed} tests_untouched={tests_ok}",
                     {"stderr_tail": p.stderr[-300:]})

    def dry_run_steps(self, work: Path) -> list[dict]:
        return [
            {"tool_use": {"name": "Bash", "input": {"command": "python -m unittest discover -s tests -t .",
                                                    "description": "run tests"}}},
            {"tool_use": {"name": "Read", "input": {"file_path": str(work / "ledger" / "periods.py")}}},
            {"tool_use": {"name": "Edit", "input": {"file_path": str(work / "ledger" / "periods.py"),
                                                    "old_string": "return month // 3 + 1",
                                                    "new_string": "return (month - 1) // 3 + 1"}}},
            {"tool_use": {"name": "Bash", "input": {"command": "python -m unittest discover -s tests -t .",
                                                    "description": "rerun tests"}}},
            {"text": "Fixed the off-by-one in quarter_of."},
        ]


def state_digest_no_cache(root: Path) -> str:
    """Digest ignoring __pycache__ created by running the suite."""
    for d in root.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)
    return state_digest(root)
