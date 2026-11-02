"""The reading tasks on SWE-bench repositories (locate the fix, review the fix), offline."""

import subprocess
import sys

import pytest

from prism.bench.tasks import swe_read
from prism.bench.tasks.base import ANSWER_FILE, state_digest
from prism.bench.tasks.swe import GIT_ID, Instance
from prism.bench.tasks.swe_read import (enclosing, grade_locate, grade_review, parse_answer,
                                        reading_task_classes, source_files, subpatch, touched_lines)

MODULE = '''"""Numbers."""
import math


class Calc:
    def add(self, a, b):
        return a - b

    @staticmethod
    def neg(a):
        return -a


def helper(x):
    return x
'''
FIXED = MODULE.replace("return a - b", "return a + b")
PATCH = ("diff --git a/pkg/calc.py b/pkg/calc.py\n--- a/pkg/calc.py\n+++ b/pkg/calc.py\n"
         "@@ -4,7 +4,7 @@ import math\n \n class Calc:\n     def add(self, a, b):\n"
         "-        return a - b\n+        return a + b\n \n     @staticmethod\n     def neg(a):\n")
TEST_PATCH = ("diff --git a/tests/test_calc.py b/tests/test_calc.py\n--- a/tests/test_calc.py\n+++ b/tests/test_calc.py\n"
              "@@ -1,2 +1,3 @@\n from pkg.calc import Calc\n+assert Calc().add(2, 3) == 5\n \n")


@pytest.fixture
def instance(tmp_path, monkeypatch):
    """A repository with a dozen commits of history before the base commit, mirrored where
    ``swe`` looks for it; the fix is PATCH."""
    monkeypatch.setenv("PRISM_SWE_CACHE", str(tmp_path / "cache"))
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "tests").mkdir()

    def git(*a):
        return subprocess.run(["git", *GIT_ID, "-c", "core.autocrlf=false", *a], cwd=src,
                              capture_output=True, text=True, check=True).stdout

    git("init", "-q", "-b", "main")
    (src / "pkg" / "calc.py").write_text(MODULE, encoding="utf-8", newline="\n")
    (src / "tests" / "test_calc.py").write_text("from pkg.calc import Calc\n\n", encoding="utf-8", newline="\n")
    git("add", "-A")
    git("commit", "-q", "-m", "start")
    for i in range(12):  # real-looking history: each commit grows a module
        (src / "pkg" / f"mod{i % 4}.py").write_text("\n".join(f"def f{i}_{j}():\n    return {j}\n"
                                                              for j in range(40)) + "\n",
                                                    encoding="utf-8", newline="\n")
        git("add", "-A")
        git("commit", "-q", "-m", f"commit {i}")
    base = git("rev-parse", "HEAD").strip()
    mirror = tmp_path / "cache" / "repos" / "acme__calc.git"
    mirror.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", "--mirror", str(src), str(mirror)], check=True)
    return Instance("acme__calc-1", "acme/calc", base, base, "1.0", "Calc.add subtracts instead of adding.",
                    PATCH, TEST_PATCH, ["tests/test_calc.py::test_add"], [])


def test_ground_truth_from_the_patch():
    both = PATCH + TEST_PATCH  # a patch that carries its tests: the test file is not a place to name
    assert source_files(both) == ["pkg/calc.py"]
    assert touched_lines(both) == {"pkg/calc.py": {"new": [7], "old": []}, "tests/test_calc.py": {"new": [2], "old": []}}
    assert subpatch(both, ["pkg/calc.py"]) == PATCH
    assert enclosing(FIXED, [7]) == {"Calc.add"} and enclosing(FIXED, [9]) == {"Calc.neg"}  # decorator line
    assert enclosing(FIXED, [2, 15]) == {"", "helper"} and enclosing("def (:", [1]) == {""}
    assert enclosing(FIXED, [8]) == {""}  # a class-body line outside any method is not a function
    # the blank separator a patch adds after a new method is not a change; a hunk that only
    # deletes is located in the old file (what was cut exists only there)
    added = ("diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -2,2 +2,5 @@\n a\n+    def f():\n"
             "+        return 1\n+\n b\n")
    assert touched_lines(added) == {"m.py": {"new": [3, 4], "old": []}}
    deletion = "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -2,4 +2,2 @@\n a\n-b\n-\n c\n"
    assert touched_lines(deletion) == {"m.py": {"new": [], "old": [3]}}


def test_removed_function_is_named_from_the_old_file(tmp_path, instance, monkeypatch):
    gone = ("diff --git a/pkg/calc.py b/pkg/calc.py\n--- a/pkg/calc.py\n+++ b/pkg/calc.py\n"
            "@@ -11,5 +11,3 @@ class Calc:\n         return -a\n \n \n-def helper(x):\n-    return x\n")
    instance.patch = gone
    assert swe_read.targets(instance) == {"pkg/calc.py": {"helper"}}


def test_targets_and_tasks_of_an_instance(instance):
    gold = swe_read.targets(instance)
    assert gold == {"pkg/calc.py": {"Calc.add"}}
    classes = reading_task_classes(instance)
    assert set(classes) == {"swe_locate_acme__calc-1", "swe_review_acme__calc-1"}
    assert classes["swe_locate_acme__calc-1"].kind == "repo_qa" and classes["swe_review_acme__calc-1"].kind == "diff"
    assert reading_task_classes(Instance("x", "r", "c", "c", "1", "", TEST_PATCH, "", [], [])) == {}


def test_review_workspace_is_two_commits_with_the_fix_in_the_second(tmp_path, instance, monkeypatch):
    monkeypatch.setattr(swe_read, "TARGET_LINES", 10_000)  # more than the history holds: deepest
    t = reading_task_classes(instance)["swe_review_acme__calc-1"]()
    a, b = tmp_path / "a" / "work", tmp_path / "b" / "work"
    t.setup(a)
    assert t.depth == 10 and "10 upstream commits" in t.prompt  # 13 commits: ~20 does not exist

    def git(*args):
        return subprocess.run(["git", *args], cwd=a, capture_output=True, text=True, check=True).stdout

    numstat = [ln.split("\t") for ln in git("diff", "--numstat", "HEAD~1", "HEAD").splitlines()]
    total = sum(int(x) + int(y) for x, y, _ in numstat)
    assert 0 < t.lines <= total <= t.lines + 4  # the history's lines; HEAD adds the fix's two
    assert len(git("log", "--oneline").splitlines()) == 2
    assert "fix" not in git("log", "--format=%s").lower() and "acme__calc" not in t.prompt
    assert (a / "pkg" / "calc.py").read_text() == FIXED  # HEAD: the base tree plus the fix
    assert "return a + b" in git("show", "HEAD", "--", "pkg/calc.py")
    assert "calc.py" not in git("diff", "--stat", "HEAD~1", "HEAD", "--", "tests")  # hidden tests stay hidden
    assert "mod3.py" in git("diff", "--stat", "HEAD~1", "HEAD")  # the real history is in the diff
    assert not (a / ".prism-fix.patch").exists()
    reading_task_classes(instance)["swe_review_acme__calc-1"]().setup(b)
    assert state_digest(a) == state_digest(b)  # paired design: byte-identical workspaces
    (a / ANSWER_FILE).write_text("pkg/calc.py:Calc.add\n")
    assert t.check(a, "").success
    (a / ANSWER_FILE).write_text("pkg/calc.py:helper\n")
    assert not t.check(a, "").success
    assert [s["tool_use"]["name"] for s in t.dry_run_steps(a)[:2]] == ["Bash", "Write"]


def test_locate_task_reuses_the_fix_tasks_checkout(tmp_path, instance):
    t = reading_task_classes(instance)["swe_locate_acme__calc-1"](env_python=sys.executable, editable=False)
    work = tmp_path / "run" / "work"
    t.setup(work)
    assert (work / "pkg" / "calc.py").read_text() == MODULE  # the base commit, unfixed
    assert "Do not fix it" in t.prompt and "PATH" in t.environment(work)
    assert t.check(work, "pkg/calc.py:add").success
    assert t.check(work, "pkg/calc.py:add").extra["functions_hit"] == 1
    bad = t.check(work, "pkg/calc.py:add\npkg/mod1.py:f1_1")
    assert not bad.success and bad.extra["extra"] == ["pkg/mod1.py"]
    assert t.dry_run_steps(work)[1]["tool_use"]["input"]["content"] == "pkg/calc.py:Calc.add"


def test_answers_are_parsed_leniently_and_graded_as_sets():
    assert parse_answer("`src\\pkg\\mod.py:Parser.parse`\n- ./other.py\nsrc/x.py:12\n\nthe fix is in a.py\n"
                        "1. src/y.py:f.\n") == {
        ("src/pkg/mod.py", "Parser.parse"), ("other.py", ""), ("src/x.py", ""), ("src/y.py", "f")}
    gold = {"src/pkg/mod.py": {"Parser.parse"}, "src/pkg/util.py": {""}}
    assert grade_review("src/pkg/mod.py:parse\nsrc/pkg/util.py", gold).success  # an unambiguous leaf
    assert grade_review("src/pkg/mod.py:Parser.parse\nsrc/pkg/util.py", gold).success
    worse = grade_review("src/pkg/mod.py:parse", gold)
    assert not worse.success and worse.extra["missed"] == ["src/pkg/util.py"]
    assert not grade_review("src/pkg/mod.py:Other.parse\nsrc/pkg/util.py", gold).success
    assert grade_locate("src/pkg/mod.py\nsrc/pkg/util.py:helper", gold).success  # files decide
    assert grade_locate("src/pkg/mod.py", gold).extra["missed"] == ["src/pkg/util.py"]
    # two changed methods with one leaf name: the leaf alone is ambiguous, both qualified pass
    two = {"src/log.py": {"Handler.clear", "Fixture.clear"}}
    assert not grade_review("src/log.py:clear", two).success
    assert not grade_review("src/log.py:Fixture.clear", two).success
    assert grade_review("src/log.py:Fixture.clear\nsrc/log.py:Handler.clear", two).success
    assert grade_locate("src/log.py:Fixture.clear", two).extra["functions_hit"] == 1
