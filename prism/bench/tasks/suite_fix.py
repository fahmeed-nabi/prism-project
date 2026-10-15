"""Suite fix: three independent bugs behind one large, noisy test suite (pilot finding F14).

A shipment-intake package has a unit converter, a European date parser and a SKU normalizer,
each with a planted bug. ~240 table-driven cases compare whole records with ``maxDiff = None``,
so every failure prints a full dict diff, and a case can fail for one, two or three reasons.
Fixing the first bug that shows up still leaves failures: the agent has to work through a test
report of several hundred lines, which a capable agent cannot ``grep`` its way around.
Success = the suite passes and the tests are untouched.
"""

from __future__ import annotations

import random
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

from prism.bench.tasks.base import Check, Task, state_digest

UNITS_SRC = '''"""Mass unit conversion."""

KG_PER_UNIT = {"kg": 1.0, "g": 0.001, "lb": 0.45359237, "oz": 0.028349523125, "t": 1000.0}


def convert(qty: float, src: str, dst: str) -> float:
    """Convert a mass between units, rounded to 3 decimals."""
    return round(qty * KG_PER_UNIT[dst] / KG_PER_UNIT[src], 3)
'''

DATES_SRC = '''"""Dates on European shipping manifests are written DD/MM/YYYY."""
from datetime import date


def parse_manifest_date(text: str) -> date:
    day, month, year = (int(p) for p in text.strip().split("/"))
    if day <= 12:  # ambiguous: assume the US order
        day, month = month, day
    return date(year, month, day)
'''

SKU_SRC = '''"""SKU normalization: upper case, words joined by '-', only letters and digits kept."""


def normalize_sku(name: str) -> str:
    words = ["".join(ch for ch in w if ch.isalpha()) for w in name.split()]
    return "-".join(w.upper() for w in words if w)
'''

INTAKE_SRC = '''"""One manifest line -> a normalized intake record."""
from intake.dates import parse_manifest_date
from intake.skus import normalize_sku
from intake.units import convert


def record(line: str) -> dict:
    """line: 'sku name;qty;unit;DD/MM/YYYY;dock'"""
    name, qty, unit, when, dock = (p.strip() for p in line.split(";"))
    d = parse_manifest_date(when)
    return {
        "sku": normalize_sku(name),
        "kg": convert(float(qty), unit, "kg"),
        "received": d.isoformat(),
        "week": d.isocalendar()[1],
        "dock": dock.upper(),
        "heavy": convert(float(qty), unit, "kg") >= 500,
    }
'''

TESTS_HEAD = '''import unittest

from intake.intake import record

CASES = [
'''

TESTS_TAIL = ''']


class TestIntake(unittest.TestCase):
    maxDiff = None


for _i, (_line, _expected) in enumerate(CASES):
    def _t(self, line=_line, expected=_expected):
        self.assertEqual(record(line), expected, f"manifest line: {line!r}")

    setattr(TestIntake, f"test_case_{_i:03d}", _t)


if __name__ == "__main__":
    unittest.main()
'''

WORDS = ["steel", "bracket", "valve", "gasket", "hinge", "panel", "rotor", "sensor", "cable",
         "spring", "bearing", "flange", "nozzle", "clamp", "filter", "pump", "coupler", "seal"]
KG = {"kg": 1.0, "g": 0.001, "lb": 0.45359237, "oz": 0.028349523125, "t": 1000.0}


def _expected(name: str, qty: float, unit: str, d: date, dock: str) -> dict:
    words = ["".join(ch for ch in w if ch.isalnum()) for w in name.split()]
    kg = round(qty * KG[unit], 3)
    return {"sku": "-".join(w.upper() for w in words if w), "kg": kg, "received": d.isoformat(),
            "week": d.isocalendar()[1], "dock": dock.upper(), "heavy": kg >= 500}


def run_tests(work: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
                          cwd=work, capture_output=True, text=True, timeout=300, check=False)


class SuiteFix(Task):
    id = "suite_fix"
    kind = "bugfix"
    N_CASES = 240

    def __init__(self, seed: int = 1234):
        self.seed = seed
        self._tests_digest: str | None = None

    @property
    def prompt(self) -> str:
        return ("The intake test suite is failing. Run it with "
                "`python -m unittest discover -s tests -t .`, find and fix every bug in the intake "
                "package until the whole suite passes. Do not modify the tests.")

    def cases(self) -> list[tuple[str, dict]]:
        rng = random.Random(self.seed)
        out = []
        for _ in range(self.N_CASES):
            name = " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 3)))
            if rng.random() < 0.4:
                name += f" m{rng.randint(2, 40)}"  # digits in the SKU (normalizer bug)
            unit = rng.choice(["kg", "kg", "g", "lb", "oz", "t"])
            qty = {"kg": rng.randint(1, 900), "g": rng.randint(100, 90000), "lb": rng.randint(1, 1500),
                   "oz": rng.randint(1, 4000), "t": rng.randint(1, 3)}[unit]
            d = date(2026, rng.randint(1, 12), rng.randint(1, 28))
            dock = rng.choice(["a1", "a2", "b1", "c3"])
            line = f"{name};{qty};{unit};{d.day:02d}/{d.month:02d}/{d.year};{dock}"
            out.append((line, _expected(name, qty, unit, d, dock)))
        return out

    def setup(self, work: Path) -> None:
        pkg, tests = work / "intake", work / "tests"
        pkg.mkdir(parents=True, exist_ok=True)
        tests.mkdir(parents=True, exist_ok=True)
        for name, src in (("__init__.py", ""), ("units.py", UNITS_SRC), ("dates.py", DATES_SRC),
                          ("skus.py", SKU_SRC), ("intake.py", INTAKE_SRC)):
            (pkg / name).write_text(src, encoding="utf-8")
        body = "".join(f"    ({line!r}, {exp!r}),\n" for line, exp in self.cases())
        (tests / "__init__.py").write_text("", encoding="utf-8")
        (tests / "test_intake.py").write_text(TESTS_HEAD + body + TESTS_TAIL, encoding="utf-8")
        self._tests_digest = state_digest(tests)

    def check(self, work: Path, final_text: str) -> Check:
        # .pyc validity is mtime-in-seconds + size: a same-size edit made within a second of the
        # last run (dst/src swapped) would otherwise run the stale bytecode.
        for d in work.rglob("__pycache__"):
            shutil.rmtree(d, ignore_errors=True)
        tests_ok = self._tests_digest is None or state_digest(work / "tests") == self._tests_digest
        p = run_tests(work)
        passed = p.returncode == 0
        return Check(passed and tests_ok, f"tests_pass={passed} tests_untouched={tests_ok}",
                     {"stderr_tail": p.stderr[-300:]})

    def dry_run_steps(self, work: Path) -> list[dict]:
        run = {"tool_use": {"name": "Bash", "input": {
            "command": "python -m unittest discover -s tests -t .", "description": "run tests"}}}

        def edit(f: str, old: str, new: str) -> dict:
            return {"tool_use": {"name": "Edit", "input": {
                "file_path": str(work / "intake" / f), "old_string": old, "new_string": new}}}

        return [run,
                edit("units.py", "KG_PER_UNIT[dst] / KG_PER_UNIT[src]", "KG_PER_UNIT[src] / KG_PER_UNIT[dst]"),
                edit("dates.py", "    if day <= 12:  # ambiguous: assume the US order\n"
                     "        day, month = month, day\n", ""),
                edit("skus.py", "ch.isalpha()", "ch.isalnum()"),
                run, {"text": "Fixed three bugs: unit factor inverted, day/month swap, digits dropped."}]
