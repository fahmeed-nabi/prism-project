"""Reading tasks on SWE-bench repositories: where is the fix, and which change is the fix.

The fix tasks (``swe.py``) showed that a real bug fix reads little: a few files, one test run
(F43). The synthetic results were strongest where the agent reads a lot (documents, diffs,
repository search), so these two task families put that workload on real repositories, with the
maintainers' patch as the ground truth:

``swe_locate_<instance_id>`` (kind ``repo_qa``): the repository at the base commit and the issue,
    as for the fix task, but the agent is asked only where the fix belongs: the source files it
    must change, with the function in each. Success = the set of files equals the files the
    maintainers' patch touches (tests, docs and changelogs excluded); the functions named are
    scored for the report. The agent has the instance's environment, so it may run the code.

``swe_review_<instance_id>`` (kind ``diff``): the repository with two commits. ``HEAD~1`` is the
    tree some tens of upstream commits before the base commit; ``HEAD`` squashes those real
    commits plus the maintainers' fix into one catch-up commit (the depth is the smallest of
    ``DEPTHS`` whose diff reaches ``TARGET_LINES`` changed lines). The agent gets the issue and
    must say which function the fix changed, out of thousands of lines of unrelated real
    changes. Success = the set of ``path:function`` pairs equals the functions the maintainers'
    patch changed (the innermost ``def`` around each changed line, ``Class.method`` for methods,
    the path alone at module level). No environment: a review reads.

Both reuse the instance files, mirrors and checkouts of ``swe.py``.
"""

from __future__ import annotations

import ast
import io
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any

from prism.bench.tasks.base import ANSWER_FILE, Check, Task
from prism.bench.tasks.swe import (GIT_ID, INSTANCES, MAX_WORK_PATH, Instance, SWETask, _extract,
                                   _git, cache_dir, has_commit, load_instances, mirror, patched_files,
                                   rmtree)

LOCATE_PREFIX = "swe_locate_"
REVIEW_PREFIX = "swe_review_"
DEPTHS = (5, 10, 20, 35, 50, 80)  # upstream commits squashed into the review commit
TARGET_LINES = 3000  # changed lines the catch-up diff should reach (diff_review: ~3,500)
_TEST_PATH = re.compile(r"(^|/)(tests?|testing)/|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$")
_DIFF_HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)$")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


# --- ground truth from the maintainers' patch -------------------------------------------------

def source_files(patch: str) -> list[str]:
    """The Python source files a patch touches, tests excluded (docs and changelogs are not .py)."""
    return [f for f in patched_files(patch) if f.endswith(".py") and not _TEST_PATH.search(f)]


def subpatch(patch: str, files: list[str]) -> str:
    """The sections of a patch that touch ``files``."""
    keep, out = False, []
    for line in patch.splitlines(keepends=True):
        m = _DIFF_HEADER.match(line)
        if m:
            keep = m.group(2) in files
        if keep:
            out.append(line)
    return "".join(out)


def touched_lines(patch: str) -> dict[str, list[int]]:
    """Per file, the new-file line numbers a patch changes: its added lines, or for a hunk that
    only deletes, the line before the deletion (the end of what was cut)."""
    out: dict[str, list[int]] = {}
    path, new_ln, in_hunk, added, deletion_at = "", 0, False, False, 0

    def close_hunk() -> None:
        if path and in_hunk and not added and deletion_at:
            out[path].append(deletion_at)

    for line in patch.splitlines():
        m = _DIFF_HEADER.match(line)
        if m:
            close_hunk()
            path, in_hunk = m.group(2), False
            out.setdefault(path, [])
            continue
        m = _HUNK.match(line)
        if m and path:
            close_hunk()
            new_ln, in_hunk, added, deletion_at = int(m.group(1)), True, False, 0
            continue
        if not in_hunk:
            continue
        if line.startswith("+"):
            out[path].append(new_ln)
            new_ln, added = new_ln + 1, True
        elif line.startswith("-"):
            deletion_at = deletion_at or max(new_ln - 1, 1)
        elif not line.startswith("\\"):  # context ("\ No newline at end of file" is neither)
            new_ln += 1
    close_hunk()
    return out


def enclosing(source: str, lines: list[int]) -> set[str]:
    """The innermost function (``Class.method`` for methods) around each line; a class body
    outside any method gives the class; module level gives ``""``."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {""}
    spans: list[tuple[int, int, str]] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                spans.append((start, child.end_lineno or start, name))
                walk(child, name + ".")
            else:
                walk(child, prefix)

    walk(tree, "")
    out = set()
    for ln in lines:
        inside = [s for s in spans if s[0] <= ln <= s[1]]
        out.add(max(inside, key=lambda s: s[0])[2] if inside else "")
    return out


def patched_sources(inst: Instance, cache: Path | None = None) -> dict[str, str]:
    """The source files of the maintainers' patch, with the patch applied: taken from the
    mirror at the base commit into a scratch directory (``git apply`` needs files, not a repo)."""
    files = source_files(inst.patch)
    if not files:
        return {}
    m = mirror(inst.repo, cache)
    tmp_root = (cache or cache_dir()) / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="patch-", dir=str(tmp_root)))
    try:
        for f in files:
            p = _git("show", f"{inst.base_commit}:{f}", cwd=m, check=False)
            if p.returncode == 0:  # a file the patch adds has no base version
                (scratch / f).parent.mkdir(parents=True, exist_ok=True)
                (scratch / f).write_text(p.stdout, encoding="utf-8", newline="\n")
        apply_patch(subpatch(inst.patch, files), scratch, inst.instance_id)
        return {f: (scratch / f).read_text(encoding="utf-8") for f in files if (scratch / f).is_file()}
    finally:
        rmtree(scratch)


def apply_patch(patch: str, cwd: Path, what: str) -> None:
    """``git apply`` from a file: a patch piped through a text-mode stdin reaches git with CRLF
    line ends on Windows and no longer matches the files."""
    pfile = cwd / ".prism-fix.patch"
    pfile.write_text(patch, encoding="utf-8", newline="\n")
    try:
        p = _git("apply", "--whitespace=nowarn", pfile.name, cwd=cwd, check=False)
    finally:
        pfile.unlink()
    if p.returncode:
        raise RuntimeError(f"{what}: the maintainers' patch does not apply: {p.stderr.strip()[:300]}")


def targets(inst: Instance, cache: Path | None = None) -> dict[str, set[str]]:
    """{source file: {function names the fix changed}}. A module-level change (``""``) counts
    only in a file with no function-level change: an import added for the fix is part of the
    function's change, not a second place to name."""
    lines = touched_lines(inst.patch)
    out = {}
    for f, src in patched_sources(inst, cache).items():
        fns = enclosing(src, lines.get(f, []))
        out[f] = fns - {""} if fns - {""} else fns
    return out


_TARGETS: dict[tuple[str, str], dict[str, set[str]]] = {}


def cached_targets(inst: Instance, cache: Path | None = None) -> dict[str, set[str]]:
    key = (inst.instance_id, inst.base_commit)
    if key not in _TARGETS:
        _TARGETS[key] = targets(inst, cache)
    return {f: set(fns) for f, fns in _TARGETS[key].items()}


# --- answers ----------------------------------------------------------------------------------

_FUNC = re.compile(r"^[A-Za-z_][\w.]*$")


def parse_answer(text: str) -> set[tuple[str, str]]:
    """``path[:function]`` lines -> {(path, function leaf)}; ``""`` = no function given."""
    out = set()
    for raw in text.splitlines():
        line = raw.strip().strip("`*-• ").replace("\\", "/").strip()
        if not line:
            continue
        path, func = line, ""
        if ":" in line:
            head, tail = line.rsplit(":", 1)
            tail = tail.strip().strip("`()")
            if _FUNC.match(tail):
                path, func = head.strip(), tail
            elif tail.isdigit():  # path:line
                path = head.strip()
        path = path.strip().strip("`").removeprefix("./")
        if path and " " not in path:
            out.add((path, func.split(".")[-1] if func else ""))
    return out


def leaf_targets(gold: dict[str, set[str]]) -> set[tuple[str, str]]:
    return {(f, fn.split(".")[-1] if fn else "") for f, fns in gold.items() for fn in fns}


def _fmt(pairs: set[tuple[str, str]]) -> list[str]:
    return sorted(f"{p}:{fn}" if fn else p for p, fn in pairs)


def grade_locate(answer: str, gold: dict[str, set[str]]) -> Check:
    got = parse_answer(answer)
    files, want = {p for p, _ in got}, set(gold)
    leaves = leaf_targets(gold)
    hit = len({t for t in leaves if t in got})
    ok = files == want
    return Check(ok, f"files={sorted(files)} expected={sorted(want)} functions={hit}/{len(leaves)}",
                 {"files_ok": ok, "missed": sorted(want - files), "extra": sorted(files - want),
                  "functions_hit": hit, "functions": len(leaves)})


def grade_review(answer: str, gold: dict[str, set[str]]) -> Check:
    got, want = parse_answer(answer), leaf_targets(gold)
    ok = got == want
    return Check(ok, f"answer={_fmt(got)} expected={_fmt(want)}",
                 {"missed": _fmt(want - got), "extra": _fmt(got - want)})


# --- the review workspace ---------------------------------------------------------------------

def changed_lines(m: Path, old: str, new: str) -> int:
    p = _git("diff", "--numstat", f"{old}..{new}", cwd=m, check=False)
    total = 0
    for line in p.stdout.splitlines():
        a, b, *_ = line.split("\t")
        if a.isdigit() and b.isdigit():  # binary files show "-"
            total += int(a) + int(b)
    return total


def review_depth(inst: Instance, cache: Path | None = None) -> tuple[int, int]:
    """(commits squashed, changed lines): the first depth whose diff reaches TARGET_LINES, else
    the deepest the history allows."""
    m = mirror(inst.repo, cache)
    found: tuple[int, int] | None = None
    for n in DEPTHS:
        if _git("rev-parse", "--verify", "-q", f"{inst.base_commit}~{n}", cwd=m, check=False).returncode:
            break
        found = (n, changed_lines(m, f"{inst.base_commit}~{n}", inst.base_commit))
        if found[1] >= TARGET_LINES:
            return found
    if found is None:
        raise RuntimeError(f"{inst.instance_id}: fewer than {DEPTHS[0]} commits before the base commit")
    return found


def _tree(m: Path, commit: str, dest: Path) -> None:
    """Extract one commit's tree into ``dest`` with the repository's own line ends (a Windows
    git set to ``core.autocrlf=true`` would otherwise archive CRLF files, which the LF patch
    then no longer matches)."""
    tar = subprocess.run(["git", "-c", "core.autocrlf=false", "archive", "--format=tar", commit],
                         cwd=m, capture_output=True, check=True, timeout=1800).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        _extract(tf, dest)


def review_checkout(inst: Instance, dest: Path, cache: Path | None = None) -> tuple[int, int]:
    """Two commits: the tree ``depth`` commits before the base commit, then the base tree with
    the maintainers' fix applied, as one catch-up commit. Returns (depth, changed lines)."""
    depth, lines = review_depth(inst, cache)
    m = mirror(inst.repo, cache)
    if not has_commit(m, inst.base_commit):
        _git("remote", "update", "--prune", cwd=m, timeout=3600)
    dest.mkdir(parents=True, exist_ok=True)
    _tree(m, f"{inst.base_commit}~{depth}", dest)
    _git("init", "--quiet", "-b", "main", cwd=dest)
    _git("config", "core.autocrlf", "false", cwd=dest)
    _git("config", "core.longpaths", "true", cwd=dest)
    _git("add", "-A", cwd=dest)
    _git(*GIT_ID, "commit", "--quiet", "-m", f"{inst.repo}: before the catch-up", cwd=dest)
    for child in dest.iterdir():  # replace the tree, keep the repository
        if child.name != ".git":
            rmtree(child) if child.is_dir() else child.unlink()
    _tree(m, inst.base_commit, dest)
    apply_patch(inst.patch, dest, inst.instance_id)
    _git("add", "-A", cwd=dest)
    _git(*GIT_ID, "commit", "--quiet", "-m", f"Catch up with upstream ({depth} commits)", cwd=dest)
    return depth, lines


# --- the tasks --------------------------------------------------------------------------------

LOCATE_PROMPT = """The Python project in the current directory ({repo}) has this issue reported against it:

<issue>
{problem}
</issue>

Do not fix it. Determine where the fix belongs. Write {answer} with one line per source file \
that must change to fix the issue, as `<file path>:<function name>` (the function or method \
whose body changes; `Class.method` for a method; the path alone for a change outside any \
function). List every file the fix must touch and no others; ignore tests, documentation and \
changelog entries. The project is installed in the active Python environment, so `python` and \
`pytest` run against this working copy."""

REVIEW_PROMPT = """The repository in the current directory ({repo}) has two commits: HEAD~1 is an older \
state of the project and HEAD is a catch-up commit that squashes {depth} upstream commits into \
one. One of the changes in HEAD fixes this issue:

<issue>
{problem}
</issue>

Which function did the fix change? Write `<file path>:<function name>` to {answer} (for example \
`src/pkg/mod.py:parse`, or `src/pkg/mod.py:Parser.parse` for a method; the path alone for a \
change outside any function), one line per function the fix changed. List only the fix, not the \
unrelated changes."""


class SWELocate(SWETask):
    """Where does the fix for this issue belong? (the instance's checkout and environment)"""

    kind = "repo_qa"

    @property
    def prompt(self) -> str:
        return LOCATE_PROMPT.format(repo=self.instance.repo, problem=self.instance.problem_statement.strip(),
                                    answer=ANSWER_FILE)

    def check(self, work: Path, final_text: str) -> Check:
        return grade_locate(self.read_answer(work, final_text), cached_targets(self.instance, self._cache))

    def dry_run_steps(self, work: Path) -> list[dict[str, Any]]:
        gold = cached_targets(self.instance, self._cache)
        answer = "\n".join(f"{f}:{fn}" if fn else f for f, fns in sorted(gold.items())
                           for fn in sorted(fns)[:1])
        words = re.findall(r"[A-Za-z_]{6,}", self.instance.problem_statement)
        return [
            {"tool_use": {"name": "Grep", "input": {"pattern": words[0] if words else "def ", "path": ".",
                                                    "output_mode": "content"}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE), "content": answer}}},
            {"text": answer},
        ]


class SWEReview(Task):
    """Which change in a real catch-up commit is the fix for this issue?"""

    instance: Instance
    kind = "diff"
    harnesses = ("claude_code",)

    def __init__(self, seed: int = 1234, cache: Path | None = None):
        self.seed = seed
        self._cache = cache
        self.depth, self.lines = 0, 0

    def _depth(self) -> int:
        if not self.depth:
            self.depth, self.lines = review_depth(self.instance, self._cache)
        return self.depth

    @property
    def prompt(self) -> str:
        return REVIEW_PROMPT.format(repo=self.instance.repo, depth=self._depth(), answer=ANSWER_FILE,
                                    problem=self.instance.problem_statement.strip())

    def setup(self, work: Path) -> None:
        if os.name == "nt" and len(str(work.resolve())) > MAX_WORK_PATH:
            raise ValueError(f"work dir {work} is too long for a real repository's tree under "
                             f"Windows' 260-character path limit: use a shorter bench --out")
        self.depth, self.lines = review_checkout(self.instance, work, self._cache)

    def check(self, work: Path, final_text: str) -> Check:
        return grade_review(self.read_answer(work, final_text), cached_targets(self.instance, self._cache))

    def dry_run_steps(self, work: Path) -> list[dict[str, Any]]:
        gold = cached_targets(self.instance, self._cache)
        answer = "\n".join(_fmt(leaf_targets(gold)))
        return [
            {"tool_use": {"name": "Bash", "input": {"command": "git show HEAD --stat",
                                                    "description": "what the catch-up commit touches"}}},
            {"tool_use": {"name": "Write", "input": {"file_path": str(work / ANSWER_FILE), "content": answer}}},
            {"text": answer},
        ]


def reading_task_classes(inst: Instance) -> dict[str, type[Task]]:
    """The two reading tasks of an instance, keyed by task id (none when the maintainers' patch
    touches no Python source outside tests: nothing to locate)."""
    if not source_files(inst.patch):
        return {}
    safe = inst.instance_id.replace("-", "_")
    locate, review = LOCATE_PREFIX + inst.instance_id, REVIEW_PREFIX + inst.instance_id
    return {
        locate: type(f"SWELocate_{safe}", (SWELocate,),
                     {"id": locate, "instance": inst, "__doc__": f"Locate the fix: SWE-bench {inst.instance_id}"}),
        review: type(f"SWEReview_{safe}", (SWEReview,),
                     {"id": review, "instance": inst, "__doc__": f"Review the fix: SWE-bench {inst.instance_id}"}),
    }


def reading_tasks(directory: Path = INSTANCES) -> dict[str, type[Task]]:
    out: dict[str, type[Task]] = {}
    for inst in load_instances(directory).values():
        out.update(reading_task_classes(inst))
    return out


def describe(inst: Instance, cache: Path | None = None) -> dict[str, Any]:
    """The ground truth and the review diff of an instance, for ``prism bench swe targets``."""
    gold = targets(inst, cache)
    depth, lines = review_depth(inst, cache)
    return {"instance_id": inst.instance_id, "files": sorted(gold), "functions": _fmt(leaf_targets(gold)),
            "qualnames": sorted(f"{f}:{fn}" if fn else f for f, fns in gold.items() for fn in fns),
            "depth": depth, "lines": lines}
