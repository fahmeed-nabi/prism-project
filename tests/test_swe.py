"""SWE-bench Verified as a task source, offline: a fake instance on a local repository."""

import json
import subprocess
import sys

import pytest

from prism.bench.tasks import swe
from prism.bench.tasks.base import state_digest
from prism.bench.tasks.swe import GIT_ID, Instance, grade, parse_pytest, patched_files, task_class

BUGGY = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
TEST_OLD = "from pkg import add\n\n\ndef test_zero():\n    assert add(0, 0) == 0\n"
TEST_NEW = TEST_OLD + "\n\ndef test_add():\n    assert add(2, 3) == 5\n"
TEST_FILE_ADDED = "from pkg import add\n\n\ndef test_one():\n    assert add(1, 1) == 2\n"
NEW_FILE_PATCH = ("diff --git a/test_more.py b/test_more.py\nnew file mode 100644\n--- /dev/null\n"
                  "+++ b/test_more.py\n@@ -0,0 +1,5 @@\n"
                  + "".join(f"+{ln}" for ln in TEST_FILE_ADDED.splitlines(keepends=True)))


def _patch(path, old, new):
    old_l, new_l = old.splitlines(keepends=True), new.splitlines(keepends=True)
    body = "".join(f"-{ln}" for ln in old_l) + "".join(f"+{ln}" for ln in new_l)
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1,{len(old_l)} +1,{len(new_l)} @@\n{body}")


@pytest.fixture
def instance(tmp_path, monkeypatch):
    """A one-file project whose history holds the fix, mirrored where ``swe`` looks for it."""
    monkeypatch.setenv("PRISM_SWE_CACHE", str(tmp_path / "cache"))
    src = tmp_path / "src"
    src.mkdir()
    (src / "pkg.py").write_text(BUGGY)
    (src / "test_pkg.py").write_text(TEST_OLD)

    def git(*a):
        return subprocess.run(["git", *GIT_ID, *a], cwd=src, capture_output=True, text=True, check=True).stdout

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD").strip()
    (src / "pkg.py").write_text(FIXED)
    git("commit", "-q", "-am", "fix")
    mirror = tmp_path / "cache" / "repos" / "acme__pkg.git"
    mirror.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", "--mirror", str(src), str(mirror)], check=True)
    return Instance("acme__pkg-1", "acme/pkg", base, base, "1.0", "add() subtracts.\n\n```\n>>> add(2, 3)\n-1\n```",
                    _patch("pkg.py", BUGGY, FIXED),
                    _patch("test_pkg.py", TEST_OLD, TEST_NEW) + NEW_FILE_PATCH,  # edits one, adds one
                    ["test_pkg.py::test_add", "test_more.py::test_one"], ["test_pkg.py::test_zero"])


def _task(inst):
    # the dev interpreter stands in for the instance's virtualenv; no editable install needed
    return task_class(inst)(env_python=sys.executable, editable=False)


def test_checkout_is_a_single_commit_without_the_fix(tmp_path, instance):
    a, b = tmp_path / "a" / "work", tmp_path / "b" / "work"
    _task(instance).setup(a)
    _task(instance).setup(b)
    assert state_digest(a) == state_digest(b) and (a / "pkg.py").read_text() == BUGGY
    log = subprocess.run(["git", "log", "--oneline"], cwd=a, capture_output=True, text=True,
                         check=True).stdout
    assert len(log.splitlines()) == 1 and "fix" not in log
    assert "acme__pkg-1" not in _task(instance).prompt and "add() subtracts" in _task(instance).prompt
    assert _task(instance).id == "swe_acme__pkg-1" and "PATH" in _task(instance).environment(a)


def test_check_applies_hidden_tests_and_grades_like_the_harness(tmp_path, instance):
    work = tmp_path / "run" / "work"
    t = _task(instance)
    t.setup(work)
    before = t.check(work, "")
    assert not before.success and before.detail == "f2p=0/2 p2p=1/1"
    assert "test_add" in (tmp_path / "run" / "swe_tests.log").read_text()
    (work / "pkg.py").write_text(FIXED)
    assert t.check(work, "").success  # the added test file from the first check is replaced
    # the agent edited the hidden tests' file: it is reset to base before the test patch applies
    (work / "test_pkg.py").write_text("")
    assert t.check(work, "").success


def test_validate_records_what_holds_on_this_machine(tmp_path, instance, monkeypatch):
    monkeypatch.setattr(swe, "ensure_env", lambda inst, cache=None, log=print: tmp_path / "env")
    monkeypatch.setattr(swe, "env_python", lambda env: sys.executable)
    monkeypatch.setattr(swe, "install_editable", lambda *a: None)
    instance.pass_to_pass.append("test_pkg.py::test_missing_here")
    result = swe.validate(instance, log=lambda *_: None)
    assert result["ok"] and result["fail_to_pass"] == ["test_pkg.py::test_add", "test_more.py::test_one"]
    assert result["pass_to_pass"] == ["test_pkg.py::test_zero"]
    assert result["p2p_dropped"] == ["test_pkg.py::test_missing_here"]
    saved = instance.save(tmp_path / "instances")
    loaded = swe.load_instances(tmp_path / "instances")["acme__pkg-1"]
    assert loaded.p2p == ["test_pkg.py::test_zero"] and json.loads(saved.read_text())["local"]["ok"]
    assert swe.swe_tasks(tmp_path / "instances")["swe_acme__pkg-1"].instance.local["ok"]


def test_pytest_summary_parsing_matches_the_harness():
    log = ("PASSED tests/t.py::test_a\nFAILED tests/t.py::test_b - AssertionError: 1 != 2\n"
           "ERROR tests/t.py::test_c\nXFAIL tests/t.py::test_d\nSKIPPED [2] tests/t.py:10: no\n"
           "SKIPPED tests/t.py::test_e\n=== 1 passed ===\n")
    assert parse_pytest(log) == {"tests/t.py::test_a": "PASSED", "tests/t.py::test_b": "FAILED",
                                 "tests/t.py::test_c": "ERROR", "tests/t.py::test_d": "XFAIL",
                                 "tests/t.py::test_e": "SKIPPED"}
    inst = Instance("x", "r", "c", "c", "1", "", "", "", ["tests/t.py::test_a", "tests/t.py::test_d"],
                    ["tests/t.py::test_b"])
    ok, extra = grade(inst, parse_pytest(log))
    assert not ok and extra["f2p"] == "2/2" and extra["p2p_failed"] == ["tests/t.py::test_b"]
    assert patched_files("diff --git a/tests/t.py b/tests/t.py\n--- a/tests/t.py\n+++ b/tests/t.py\n"
                      "diff --git a/tests/u.py b/tests/u.py\n") == ["tests/t.py", "tests/u.py"]


def test_specs_cover_the_pytest_repositories():
    assert swe.spec_for("pytest-dev/pytest", "5.4").pins
    old, new = swe.spec_for("sphinx-doc/sphinx", "3.5"), swe.spec_for("sphinx-doc/sphinx", "7.2")
    assert {"setuptools<81", "docutils<0.18", "Jinja2<3.1"} <= set(old.constraints)
    assert new.constraints == ("docutils<0.22",) and not new.pins
    assert swe.spec_for("pallets/flask", "2.3").python == "3.11"
    with pytest.raises(ValueError):
        swe.spec_for("django/django", "4.2")
