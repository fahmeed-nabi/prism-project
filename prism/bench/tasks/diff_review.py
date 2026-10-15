"""Diff review: find the one behavioral change inside a large "pure refactor" commit (F14).

A git repo of ~25 pricing modules gets a refactor commit that renames every local variable, adds
type hints and docstrings, and reorders each module's functions: a diff of several thousand
lines in which every comparison line changes text. Exactly one hunk also changes behavior (its
``<`` and ``<=`` are swapped). Both operators occur throughout, so ``grep`` matches hundreds of
renamed lines and the agent has to pair removed and added lines to find it. Success = the answer names the right file and function.
"""

from __future__ import annotations

import os
import random
import re
import subprocess
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

PACKAGES = ["billing", "pricing", "shipping", "tax", "loyalty"]
NOUNS = ["overage", "quota", "discount", "surcharge", "rebate", "credit", "deposit", "penalty",
         "fee", "allowance", "markup", "refund", "tariff", "levy", "bonus"]
VERBS = ["apply", "compute", "cap", "scale", "adjust", "settle", "prorate", "clamp"]
OLD_NAMES = {"amount": "value", "limit": "cap", "rate": "factor", "total": "subtotal",
             "extra": "excess", "floor": "minimum"}
TEMPLATES = [
    ("def {name}(amount, limit, rate):\n"
     "    total = amount * rate\n"
     "    if total {op} limit:\n"
     "        return round(total, 2)\n"
     "    extra = total - limit\n"
     "    return round(limit + extra * {k}, 2)\n"),
    ("def {name}(amount, limit, rate):\n"
     "    floor = limit * {k}\n"
     "    total = amount - amount * rate\n"
     "    if total {op} floor:\n"
     "        return round(floor, 2)\n"
     "    return round(total, 2)\n"),
    ("def {name}(amount, limit, rate):\n"
     "    extra = max(0, amount - limit)\n"
     "    total = amount + extra * rate\n"
     "    if extra {op} {k} * limit:\n"
     "        return round(total, 2)\n"
     "    return round(total * (1 - rate / 10), 2)\n"),
]
GIT_ENV = {"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
           "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.com"}


def _refactor(src: str) -> str:
    """Rename locals, add hints and a docstring: same behavior."""
    for old, new in OLD_NAMES.items():
        src = re.sub(rf"\b{old}\b", new, src)
    src = re.sub(r"def (\w+)\(value, cap, factor\):",
                 r"def \1(value: float, cap: float, factor: float) -> float:", src)
    return re.sub(r"(-> float:\n)", lambda m: m.group(1) + '    """See the pricing guide."""\n',
                  src)


class DiffReview(Task):
    id = "diff_review"
    kind = "diff"

    def __init__(self, seed: int = 1234):
        self.seed = seed

    def _modules(self) -> dict[str, list[tuple[str, str, str]]]:
        """{path: [(function name, source, its comparison operator), ...]}"""
        rng = random.Random(self.seed)
        mods: dict[str, list[tuple[str, str, str]]] = {}
        for pkg in PACKAGES:
            for noun in rng.sample(NOUNS, 5):
                funcs, names = [], set()
                while len(funcs) < 8:
                    name = f"{rng.choice(VERBS)}_{noun}_{rng.choice(['rule', 'step', 'band', 'tier', 'line', 'cycle'])}"
                    if name in names:
                        continue
                    names.add(name)
                    k = rng.choice(["0.5", "0.25", "0.75", "1.5", "2"])
                    op = rng.choice(["<", "<="])
                    funcs.append((name, rng.choice(TEMPLATES).format(name=name, k=k, op="{op}"), op))
                mods[f"{pkg}/{noun}.py"] = funcs
        return mods

    @property
    def target(self) -> tuple[str, str]:
        """A function built from the third template: only there do the two branches differ at
        the boundary, so swapping ``<``/``<=`` really changes behavior."""
        mods = self._modules()
        for path in sorted(mods)[13:] + sorted(mods)[:13]:
            for name, src, _ in mods[path]:
                if "if extra {op}" in src:
                    return path, name
        raise AssertionError("no boundary-sensitive function generated")

    @property
    def prompt(self) -> str:
        return ("The latest commit in this repository (HEAD) is described as a pure refactor with "
                "no behavior change. That is not quite true: exactly one function behaves "
                "differently after it. Find it. Write `<file path>:<function name>` (for example "
                f"`billing/fee.py:apply_fee_rule`) to {ANSWER_FILE}.")

    def _write(self, work: Path, refactored: bool) -> None:
        tpath, tfunc = self.target
        rng = random.Random(self.seed + 1)
        for path, funcs in self._modules().items():
            out = []
            for name, src, op in funcs:
                if refactored and (path, name) == (tpath, tfunc):
                    op = {"<": "<=", "<=": "<"}[op]
                body = src.replace("{op}", op)
                out.append(_refactor(body) if refactored else body)
            if refactored:  # reorder: alphabetical, as a "tidy-up"
                out = [b for _, b in sorted(zip([f[0] for f in funcs], out, strict=True))]
            else:
                rng.shuffle(out)
            header = f'"""{path.split("/")[0].capitalize()} rules: {Path(path).stem}."""\n\n\n'
            f = work / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(header + "\n\n".join(out), encoding="utf-8")
        for pkg in PACKAGES:
            (work / pkg / "__init__.py").write_text("", encoding="utf-8")

    def _git(self, work: Path, *args: str, when: str) -> None:
        env = {**os.environ, **GIT_ENV, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main", *args],
                       cwd=work, env=env, check=True, capture_output=True)

    def setup(self, work: Path) -> None:
        work.mkdir(parents=True, exist_ok=True)
        self._git(work, "init", "-q", when="2026-09-01T10:00:00Z")
        self._write(work, refactored=False)
        self._git(work, "add", "-A", when="2026-09-01T10:00:00Z")
        self._git(work, "commit", "-q", "-m", "Pricing rules v1", when="2026-09-01T10:00:00Z")
        self._write(work, refactored=True)
        self._git(work, "add", "-A", when="2026-09-02T10:00:00Z")
        self._git(work, "commit", "-q", "-m",
                  "refactor: rename locals, add type hints, sort functions (no behavior change)",
                  when="2026-09-02T10:00:00Z")

    def check(self, work: Path, final_text: str) -> Check:
        ans = self.read_answer(work, final_text).replace("\\", "/")
        path, func = self.target
        ok = func in ans and path in ans
        return Check(ok, f"answer={ans[:80]!r} expected={path}:{func}")

    def dry_run_steps(self, work: Path) -> list[dict]:
        path, func = self.target
        return [
            {"tool_use": {"name": "Bash", "input": {"command": "git show HEAD",
                                                    "description": "show the refactor"}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": f"{path}:{func}"}}},
            {"text": f"{path}:{func}"},
        ]
