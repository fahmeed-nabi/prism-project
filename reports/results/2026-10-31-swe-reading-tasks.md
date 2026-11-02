# Reading tasks on SWE-bench repositories: locate the fix, review the fix

**Date:** 2026-10-31. **Status:** built, verified offline and with one live run each; the batch is planned ([plans/swe-reading-cc.json](../../plans/swe-reading-cc.json)) and not yet run.

The SWE-bench pilot (F43) found that a real bug fix reads little: a few files of a few hundred lines, one test run, peak contexts of 33–45K tokens, and in half the cells nothing large enough for the Planner to price. The synthetic matrix's savings came from tasks built to produce large tool outputs (documents, diffs, repository search), and the one clear SWE win was the instance whose baseline read the most. So the question "does Prism's effect survive on real material" needs real tasks whose work *is* reading. Two task families now put that workload on the same repositories, with the maintainers' patch as the ground truth, so no answer is hand-written.

## The tasks

| task | kind | workspace | the agent is asked | success |
|---|---|---|---|---|
| `swe_locate_<id>` | `repo_qa` | the fix task's checkout and environment (the repository at the base commit, the instance's virtualenv on PATH) | the issue text; "do not fix it: write the source files that must change, as `path:function`" | the set of files equals the source files the maintainers' patch touches (tests, docs and changelogs excluded); the functions named are scored for the report |
| `swe_review_<id>` | `diff` | two commits: `HEAD~1` is the tree *n* upstream commits before the base commit, `HEAD` squashes those *n* real commits plus the maintainers' fix into one catch-up commit; no environment | the issue text; "one change in HEAD fixes it: which function did the fix change?" | the set of `path:function` pairs equals the functions the patch changed |

The review depth *n* is the smallest of 5, 10, 20, 35, 50, 80 whose diff reaches 3,000 changed lines (the synthetic `diff_review` is ~3,500), so the fix hides in a real diff of that size; sphinx's history is dense enough that the diffs run to 7–27K lines. The ground truth per function is the innermost `def` around each non-blank line the patch adds (`Class.method` for methods, nested functions by their dotted name, the path alone for a change outside any function; a module-level change such as an added import counts only in a file with no function-level change; a hunk that only deletes is located in the old file, so a removed function is named). Answers are parsed leniently (backslashes, backticks, list markers) and graded as sets of `path:function`; a function given by its leaf name (`clear` for `LogCaptureHandler.clear`) matches when exactly one changed function in that file has that leaf. `prism bench swe targets` prints the ground truth and the review diff of every instance.

Both workspaces are built from the mirrors and the single-commit checkouts of the fix task source; the review tree is extracted with the repository's own line ends and the patch applied from a file (git for Windows is set to `core.autocrlf=true` on this machine, and a patch piped through a text-mode stdin reaches git with CRLF, which the LF files then no longer match). Paired runs get byte-identical workspaces (`state_digest`), and nothing in the tree names the instance or the fix.

## Ground truth on the validated slice

| instance | review commit | fix (file:function) |
|---|---|---|
| `pallets__flask-5014` | 35 commits, 3,274 lines | `src/flask/blueprints.py:Blueprint.__init__` |
| `psf__requests-5414` | 80 commits, 2,856 lines | `requests/models.py:PreparedRequest.prepare_url` |
| `psf__requests-6028` | 80 commits, 2,378 lines | `requests/utils.py:prepend_scheme_if_needed` |
| `pylint-dev__pylint-4970` | 20 commits, 5,922 lines | `pylint/checkers/similar.py:Similar.run` |
| `pylint-dev__pylint-6386` | 35 commits, 3,132 lines | 5 functions in 4 files |
| `pylint-dev__pylint-6903` | 35 commits, 3,083 lines | `pylint/lint/run.py:_query_cpu` |
| `pylint-dev__pylint-7080` | 80 commits, 2,444 lines | `pylint/lint/expand_modules.py:_is_ignored_file` |
| `pylint-dev__pylint-7277` | 80 commits, 3,733 lines | `pylint/__init__.py:modify_sys_path` |
| `pylint-dev__pylint-8898` | 80 commits, 2,872 lines | `argument.py:_regexp_csv_transfomer`, `utils/__init__.py`, `utils.py:_check_regexp_csv` |
| `pytest-dev__pytest-10051` | 35 commits, 3,611 lines | `logging.py:LogCaptureFixture.clear`, `logging.py:LogCaptureHandler.clear` |
| `pytest-dev__pytest-10081` | 50 commits, 4,040 lines | `src/_pytest/unittest.py:TestCaseFunction.runtest` |
| `pytest-dev__pytest-10356` | 80 commits, 3,213 lines | `structures.py:get_unpacked_marks`, `structures.py:store_mark` |
| `pytest-dev__pytest-5262` | 20 commits, 3,053 lines | `src/_pytest/capture.py:EncodedFile.mode` |
| `pytest-dev__pytest-6202` | 80 commits, 2,952 lines | `src/_pytest/python.py:PyobjMixin.getmodpath` |
| `pytest-dev__pytest-7205` | 80 commits, 3,466 lines | `src/_pytest/setuponly.py:_show_fixture_action` |
| `pytest-dev__pytest-7236` | 50 commits, 3,962 lines | 4 functions in `src/_pytest/unittest.py` |
| `pytest-dev__pytest-7324` | 5 commits, 4,391 lines | `expression.py:MatcherAdapter.__getitem__`, `expression.py:not_expr` |
| `pytest-dev__pytest-7432` | 35 commits, 3,758 lines | `src/_pytest/skipping.py:pytest_runtest_makereport` |
| `pytest-dev__pytest-7521` | 35 commits, 4,336 lines | `src/_pytest/capture.py:FDCaptureBinary.__init__` |
| `pytest-dev__pytest-8399` | 80 commits, 5,007 lines | 5 nested fixture functions in `python.py` and `unittest.py` |
| `sphinx-doc__sphinx-10614` | 35 commits, 3,119 lines | `sphinx/ext/inheritance_diagram.py:html_visit_inheritance_diagram` |
| `sphinx-doc__sphinx-11445` | 35 commits, 3,360 lines | `sphinx/util/rst.py:prepend_prolog` |
| `sphinx-doc__sphinx-8475` | 50 commits, 3,124 lines | `sphinx/builders/linkcheck.py:check_uri` (nested in `check_thread`) |
| `sphinx-doc__sphinx-8721` | 80 commits, 3,135 lines | `sphinx/ext/viewcode.py:collect_pages` |
| `sphinx-doc__sphinx-9258` | 20 commits, **27,361 lines** | `sphinx/domains/python.py:PyXrefMixin.make_xrefs` |
| `sphinx-doc__sphinx-9591` | 10 commits, 7,958 lines | `sphinx/domains/python.py:PyProperty.handle_signature` |
| `sphinx-doc__sphinx-9698` | 35 commits, 6,886 lines | `sphinx/domains/python.py:PyMethod.get_index_text` |
| `mwaskom__seaborn-3187` | 35 commits, 3,008 lines | `scales.py:ContinuousBase._setup`, `utils.py:locator_to_legend_entries` |

Twenty instances have a single function to name; the review task is exact-set, so the batch takes those (plus `sphinx-9258` for the largest diff). An independent review of the ground-truth code (Oct 31) found three defects before any batch ran, all fixed: a blank separator line a patch adds after a new method had made the bare class name a required answer (`pytest-10051`, `pytest-5262`), two methods sharing a leaf name in one file collapsed into one target (`pytest-10051`'s two `clear`s), and a hunk that only deletes credited the function before the cut instead of the removed one (no fetched instance, two in the wider pool).

## Verification

- Offline: `prism bench run --mock --tasks swe_locate_psf__requests-5414,swe_review_psf__requests-5414 --conditions C0_baseline,C11_planner_idle` passes; unit tests build both workspaces on a fake repository with history and check the ground truth, the paired digests, that the hidden tests stay hidden and that the fix is not in the history.
- Live, one run each on `psf__requests-5414` (`C0_recheck7`, Oct 31), both correct. Locate: $0.264, 5 calls, peak 34K, the agent read the issue, grepped, read `models.py` and answered `PreparedRequest.prepare_url`. Review: $0.115, 4 calls, peak 34K: the issue text names the behaviour closely enough that the agent went straight to `git diff HEAD~1 HEAD -- requests/models.py | head -100` and never looked at the other 2,800 changed lines. That is a property of the task worth knowing before the batch: where the issue points at a file, a real review narrows first and the large diff is never read; the instances whose issues are vaguer (sphinx, pylint) are where the diff gets read.

## The batch

[plans/swe-reading-cc.json](../../plans/swe-reading-cc.json): ten instances × {locate, review} × {`C0_recheck7`, `C11_planner_v5`, `C11_planner_idle`} × 2 reps = 120 runs. Seven of the ten instances are from the fix pilot, so the three task kinds on the same repository can be read side by side; `C11_planner_idle` is the Planner priced and logged but never applied, which measures Prism's presence apart from its decisions (F43). The full fix slice with the same three conditions is [plans/swe-slice-cc.json](../../plans/swe-slice-cc.json) (28 instances × 3 reps = 252 runs).
