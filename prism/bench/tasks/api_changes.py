"""API changes: list the public functions whose signature changed between two tags (a second
diff task).

A git repo of 12 modules (~150 functions) is tagged ``v2.0``; five commits later HEAD is tagged
``v2.1``. Those commits rewrite almost every function body (type hints and docstrings, renamed
locals, debug logging), so ``git diff v2.0 v2.1`` runs to thousands of lines. Among them, four
public functions really change their parameters (one added keyword-only parameter, renamed
parameters, a removed parameter, a changed default). Look-alikes that must not be listed:
annotations added everywhere (not a change by the prompt's definition), a private function's
change, and a parameter added in one commit and removed again in a later one (no net change).
Unlike ``diff_review`` (one hunk in one commit), the answer is a set, read across commits.
"""

from __future__ import annotations

import os
import random
import re
import subprocess
from pathlib import Path

from prism.bench.tasks.base import ANSWER_FILE, Check, Task

MODULES = ["invoices", "ledgers", "reports", "accounts", "payments", "taxes", "exports",
           "imports", "audits", "budgets", "forecasts", "transfers"]
VERBS = ["load", "save", "build", "check", "format", "split", "merge", "scan", "sum", "rank",
         "filter", "group", "render", "count", "match"]
NOUNS = ["rows", "entries", "totals", "items", "lines", "records", "batches", "periods",
         "codes", "labels", "notes", "flags"]
PARAMS = ["data", "items", "limit", "key", "mode", "width", "prefix", "scale"]
GIT_ENV = {"GIT_AUTHOR_NAME": "Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
           "GIT_COMMITTER_NAME": "Dev", "GIT_COMMITTER_EMAIL": "dev@example.com"}

# name -> module, signature per stage (stages 0..5: v2.0 then after each of the five commits)
SPECIAL = {
    "parse_invoice": ("invoices", {0: "text, strict", 2: "text, strict, *, locale='en'"}),
    "merge_ledgers": ("ledgers", {0: "a, b", 4: "left, right"}),
    "export_report": ("exports", {0: "report, fmt='csv', compress=False", 4: "report, fmt='csv'"}),
    "retry_transfer": ("transfers", {0: "op, attempts=3", 5: "op, attempts=5"}),
    "_normalize_row": ("imports", {0: "row, keep", 4: "row"}),  # private
    "rotate_keys": ("accounts", {0: "keys, n", 2: "keys, n, seed", 4: "keys, n"}),  # reverted
}
CHANGED = {"parse_invoice", "merge_ledgers", "export_report", "retry_transfer"}
COMMITS = [
    "style: type hints and docstrings",
    "feat: locale-aware invoice parsing; seeded key rotation",
    "refactor: clearer local names",
    "fix: drop seed from rotate_keys; tidy ledger and export APIs",
    "chore: debug logging; more transfer retries",
]


def _names(sig: str) -> list[str]:
    return [p.split("=")[0].strip() for p in sig.split(",") if p.strip() not in ("*", "")]


def _hinted(sig: str) -> str:
    """Annotate every parameter (a default keeps its value)."""
    out = []
    for p in (x.strip() for x in sig.split(",")):
        if p == "*":
            out.append(p)
        elif "=" in p:
            name, default = (s.strip() for s in p.split("=", 1))
            kind = {"'": "str", "F": "bool", "T": "bool"}.get(default[0], "int")
            out.append(f"{name}: {kind} = {default}")
        else:
            out.append(f"{p}: object")
    return ", ".join(out)


class APIChanges(Task):
    id = "api_changes"
    kind = "diff"

    def __init__(self, seed: int = 1234):
        self.seed = seed

    def functions(self) -> dict[str, list[tuple[str, dict[int, str]]]]:
        """{module: [(function name, {stage: signature}), ...]}"""
        rng = random.Random(self.seed)
        mods: dict[str, list[tuple[str, dict[int, str]]]] = {m: [] for m in MODULES}
        taken = set(SPECIAL)
        for m in MODULES:
            while len(mods[m]) < 12:
                name = f"{rng.choice(VERBS)}_{rng.choice(NOUNS)}"
                if rng.random() < 0.15:
                    name = "_" + name
                if name in taken or name.lstrip("_") in taken:
                    continue
                taken.add(name)
                params = rng.sample(PARAMS, rng.randint(1, 3))
                if rng.random() < 0.3:
                    params[-1] += f"={rng.randint(1, 9)}"
                mods[m].append((name, {0: ", ".join(params)}))
        for name, (m, sigs) in SPECIAL.items():
            mods[m].insert(rng.randrange(len(mods[m])), (name, sigs))
        return mods

    @staticmethod
    def signature(sigs: dict[int, str], stage: int) -> str:
        return sigs[max(s for s in sigs if s <= stage)]

    def render(self, name: str, sigs: dict[int, str], stage: int) -> str:
        sig = self.signature(sigs, stage)
        params = _names(sig)
        acc = "acc" if stage < 3 else "running_total"
        item = "value" if stage < 3 else "current"
        head = f"def {name}({_hinted(sig) if stage >= 1 else sig}){' -> int' if stage >= 1 else ''}:"
        body = []
        if stage >= 1:
            body.append(f'    """{name.lstrip("_").replace("_", " ").capitalize()}."""')
        if stage >= 5:
            body.append(f'    log.debug("{name} called")')
        body.append(f"    {acc} = 0")
        for p in params:
            body += [f"    for {item} in str({p}):", f"        {acc} += ord({item}) % 7"]
        body.append(f"    return {acc}")
        return "\n".join([head, *body])

    def write(self, work: Path, stage: int) -> None:
        for m, funcs in self.functions().items():
            header = [f'"""{m.capitalize()} helpers."""', ""]
            if stage >= 5:
                header += ["import logging", "", "log = logging.getLogger(__name__)", ""]
            src = "\n".join(header) + "\n\n" + "\n\n\n".join(self.render(n, s, stage) for n, s in funcs)
            (work / "acme").mkdir(parents=True, exist_ok=True)
            (work / "acme" / f"{m}.py").write_text(src + "\n", encoding="utf-8")
        (work / "acme" / "__init__.py").write_text("", encoding="utf-8")

    def _git(self, work: Path, *args: str, when: str) -> None:
        env = {**os.environ, **GIT_ENV, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main", *args],
                       cwd=work, env=env, check=True, capture_output=True)

    def setup(self, work: Path) -> None:
        work.mkdir(parents=True, exist_ok=True)
        self._git(work, "init", "-q", when="2026-09-01T10:00:00Z")
        for stage in range(6):
            when = f"2026-09-{stage + 1:02d}T10:00:00Z"
            self.write(work, stage)
            self._git(work, "add", "-A", when=when)
            self._git(work, "commit", "-q", "-m", "acme 2.0" if stage == 0 else COMMITS[stage - 1],
                      when=when)
            if stage in (0, 5):
                self._git(work, "tag", "v2.0" if stage == 0 else "v2.1", when=when)

    @property
    def prompt(self) -> str:
        return ("We are writing release notes for acme v2.1 (git tag v2.1; the previous release is "
                "tag v2.0). List every public function (name not starting with an underscore) "
                "whose signature differs between v2.0 and v2.1: a parameter added, removed or "
                "renamed, its order or kind (positional or keyword-only) changed, or its default "
                "value changed. Type annotations and return types do not count. Write the function "
                f"names to {ANSWER_FILE}, one per line.")

    def all_names(self) -> set[str]:
        return {n for funcs in self.functions().values() for n, _ in funcs}

    def check(self, work: Path, final_text: str) -> Check:
        ans = self.read_answer(work, final_text)
        names = self.all_names()
        found = {w for w in re.findall(r"\b_?[a-z]+_[a-z_]+\b", ans) if w in names}
        return Check(found == CHANGED, f"answer={sorted(found)} expected={sorted(CHANGED)}")

    def dry_run_steps(self, work: Path) -> list[dict]:
        return [
            {"tool_use": {"name": "Bash", "input": {"command": "git diff v2.0 v2.1",
                                                    "description": "changes since v2.0"}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE),
                                                     "content": "\n".join(sorted(CHANGED))}}},
            {"text": ", ".join(sorted(CHANGED))},
        ]
