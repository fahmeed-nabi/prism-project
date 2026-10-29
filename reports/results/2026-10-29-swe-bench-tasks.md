# SWE-bench Verified as a PrismBench task source

**Date:** 2026-10-29. **Status:** task source built and validated offline; no live runs yet (pilot plan: [plans/swe-pilot-cc.json](../../plans/swe-pilot-cc.json)).

Every PrismBench result so far comes from synthetic tasks: workspaces generated to force large tool outputs, and the Planner's priors are calibrated on them alone. The plan (§7.1) always listed real SWE-bench Verified instances as the bug-fix task. This page describes the task source that makes them PrismBench tasks (`swe_<instance_id>`), what had to change to run them faithfully on this machine, and which instances hold here.

## What an instance is, and what the agent sees

An instance is one GitHub issue with the maintainers' fix (`patch`), the tests that came with it (`test_patch`), and two test lists: `FAIL_TO_PASS` (fail before the fix, pass after) and `PASS_TO_PASS` (must keep passing). The agent gets:

- the repository at the commit before the fix, checked out as a **single-commit git repository** (`git archive` of the base commit, committed fresh), so `git diff` works but the fix cannot be read from history;
- the issue text, verbatim, with one paragraph of instructions: fix the issue, `python` and `pytest` run against the working copy, keep the existing tests passing;
- the repository installed as editable in a **virtualenv built for the instance** (the SWE-bench harness's Python version and package pins), first on PATH.

The checker then does what the SWE-bench harness does: resets the files the test patch touches to the base commit, applies the hidden test patch, runs `pytest -rA` on those files, reads the statuses off the short summary, and passes the run only when every FAIL_TO_PASS and every PASS_TO_PASS test passes. The test log is kept next to the run's harness output (`swe_tests.log`).

## Faithfulness to the harness, and the deviations

The official harness runs every instance in a Docker image. There is no Docker here, so the per-instance environment is a `uv` virtualenv under `%LOCALAPPDATA%\prism\swe\envs`, built once per environment-setup commit and shared by every run of its instances. The build follows the harness's `python.py` constants for each repository: the Python version (3.9 for pytest, pylint, sphinx, requests and seaborn; 3.11 for flask 2.3), its `pip_packages` pins, the repository's requirements file where the harness installs one, and the project's own install target (`-e .`, `-e .[test]`, `-e .[dev]`). The deviations, each forced by something the harness does with Docker or `sed`:

| Harness | Here | Why |
|---|---|---|
| Edits `setup.py` with `sed` to cap Sphinx 3.x/4.x dependencies (Jinja2, MarkupSafe, alabaster, sphinxcontrib-*) | The same caps as resolver **constraints** | The agent's checkout must be the real base commit, not a patched one |
| `tox -e py39` for Sphinx | `pytest -rA` directly, in the same environment | tox would re-create the environment; the test command is the same |
| Re-runs the install at the base commit inside the instance image | `uv pip install -e .` **with dependencies** at the start of every run | Dependencies drift between the environment commit and the base commit: pytest 5.4's base commits still import `wcwidth` and `atomicwrites`, which the later environment commit had dropped |
| Build isolation as pip does it | Falls back to `--no-build-isolation` when the project pins a setuptools older than PEP 660 | pylint 2.15 pins `setuptools~=62.6`, which cannot build an editable wheel for uv |
| Nothing (2024 images) | `setuptools<81` and `docutils<0.18`/`<0.20`/`<0.22` by Sphinx version | setuptools 81 removed `pkg_resources` and docutils 0.22 removed `docutils.utils.roman`, both imported by every Sphinx app of that era |
| Linux | Windows: each test run gets its own `TEMP`; the checkout is written through extended-length paths | pytest's own suite prunes a shared temp root (two runs at once broke each other); the repositories' deeper files pass 260 characters under a run directory |

What stays identical: the base commit's content, the issue text, the test command and its parser, and the pass criterion.

## Validation: which instances hold on this machine

`prism bench swe validate` proves each instance before it can be a task: a fresh checkout, the hidden tests applied, FAIL_TO_PASS must fail; the maintainers' patch applied, FAIL_TO_PASS and PASS_TO_PASS must pass. The test lists that hold here are recorded in the instance file (`local`), and the checker grades against those, so a test that fails on Windows regardless of the fix is never blamed on the agent. 32 candidates were fetched from the six pytest-based repositories of Verified (django, sympy, astropy, matplotlib, scikit-learn and xarray need their own test runners or compiled stacks and are left for later).

| repo | v | instance | difficulty | F2P | P2P | hold here | tests s | issue chars | patch lines |
|---|---|---|---|---|---|---|---|---|---|
| flask | 2.3 | `pallets__flask-5014` | <15 min fix | 1 | 59 | 1/59 | 3.2 | 195 | 13 |
| pylint | 2.10 | `pylint-dev__pylint-4970` | <15 min fix | 1 | 17 | 1/17 | 5.2 | 618 | 12 |
| pylint | 2.14 | `pylint-dev__pylint-6386` | 15 min - 1 hour | 1 | 7 | 1/7 | 8.2 | 739 | 80 |
| pylint | 2.15 | `pylint-dev__pylint-6903` | <15 min fix | 1 | 8 | 1/8 | 22.3 | 2,662 | 17 |
| pylint | 2.15 | `pylint-dev__pylint-7080` | 15 min - 1 hour | 1 | 120 | 1/104 | 48.2 | 24,770 | 11 |
| pylint | 2.15 | `pylint-dev__pylint-7277` | <15 min fix | 1 | 122 | 1/106 | 68.4 | 1,087 | 16 |
| pylint | 3.0 | `pylint-dev__pylint-8898` | 1-4 hours | 1 | 18 | 1/17 | 11.3 | 3,455 | 76 |
| pytest | 4.5 | `pytest-dev__pytest-5262` | <15 min fix | 1 | 108 | 1/108 | 38.5 | 4,789 | 14 |
| pytest | 5.2 | `pytest-dev__pytest-6202` | <15 min fix | 1 | 72 | 1/66 | 24.1 | 2,157 | 13 |
| pytest | 5.4 | `pytest-dev__pytest-7205` | <15 min fix | 10 | 16 | 10/16 | 6.6 | 4,267 | 18 |
| pytest | 5.4 | `pytest-dev__pytest-7236` | 15 min - 1 hour | 1 | 51 | 1/51 | 11.5 | 2,692 | 39 |
| pytest | 5.4 | `pytest-dev__pytest-7324` | 15 min - 1 hour | 3 | 58 | 3/58 | 2.8 | 469 | 34 |
| pytest | 5.4 | `pytest-dev__pytest-7432` | <15 min fix | 1 | 77 | 1/77 | 19.9 | 773 | 13 |
| pytest | 6.0 | `pytest-dev__pytest-7521` | <15 min fix | 2 | 125 | 2/125 | 31.2 | 3,893 | 11 |
| pytest | 6.3 | `pytest-dev__pytest-8399` | 15 min - 1 hour | 1 | 59 | 1/59 | 17.1 | 1,083 | 51 |
| pytest | 7.2 | `pytest-dev__pytest-10051` | 15 min - 1 hour | 1 | 15 | 1/15 | 3.5 | 1,371 | 31 |
| pytest | 7.2 | `pytest-dev__pytest-10081` | <15 min fix | 1 | 63 | 1/63 | 16.3 | 2,905 | 15 |
| pytest | 7.2 | `pytest-dev__pytest-10356` | 1-4 hours | 1 | 79 | 1/79 | 11.9 | 5,278 | 54 |
| requests | 2.26 | `psf__requests-5414` | <15 min fix | 1 | 130 | 1/130 | 6.9 | 1,428 | 12 |
| requests | 2.27 | `psf__requests-6028` | 15 min - 1 hour | 2 | 185 | 2/182 | 3.1 | 1,268 | 14 |
| seaborn | 0.12 | `mwaskom__seaborn-3187` | 15 min - 1 hour | 2 | 248 | 2/246 | 121.8 | 1,438 | 32 |
| sphinx | 3.4 | `sphinx-doc__sphinx-8475` | <15 min fix | 1 | 17 | 1/17 | 114.7 | 766 | 21 |
| sphinx | 3.5 | `sphinx-doc__sphinx-8721` | <15 min fix | 1 | 3 | 1/3 | 13.5 | 562 | 14 |
| sphinx | 4.1 | `sphinx-doc__sphinx-9258` | <15 min fix | 1 | 45 | 1/45 | 14.6 | 516 | 12 |
| sphinx | 4.2 | `sphinx-doc__sphinx-9591` | <15 min fix | 1 | 44 | 1/44 | 13.3 | 1,977 | 13 |
| sphinx | 4.3 | `sphinx-doc__sphinx-9698` | <15 min fix | 1 | 45 | 1/45 | 13.3 | 817 | 12 |
| sphinx | 7.1 | `sphinx-doc__sphinx-11445` | 15 min - 1 hour | 2 | 8 | 2/8 | 15.2 | 1,791 | 46 |
| sphinx | 7.2 | `sphinx-doc__sphinx-10614` | 15 min - 1 hour | 1 | 5 | 1/5 | 24.7 | 3,078 | 24 |

"Hold here" is FAIL_TO_PASS / PASS_TO_PASS tests that behave as specified on this machine; "tests s" is one run of the instance's test files. Every FAIL_TO_PASS test of the 28 holds; 44 PASS_TO_PASS tests across six instances do not (16 each in the two pylint 2.15 suites, 6 in pytest 5.2: Windows-only failures) and are left out of the recorded lists, so the agent is graded on the tests that can tell its fix apart. Four fetched instances were dropped as platform-bound: `pytest-dev__pytest-7982` (its test creates a symlink, which needs a privilege on Windows), `sphinx-doc__sphinx-10323` (its FAIL_TO_PASS test carries `xfail(os.name != "posix")`, so it counts as passing before the fix), `sphinx-doc__sphinx-10435` (needs a LaTeX toolchain) and `psf__requests-2317` (requests 2.4's suite talks to httpbin.org). `sphinx-doc__sphinx-10614` needs graphviz, now on PATH.

Seventeen of the 32 failed the first pass. Twelve were the harness's fault, not the platform's, and are the rows of the deviations table above (missing base-commit dependencies, pkg_resources, docutils, the pylint build backend, the shared temp root, a test patch that adds files applied twice during validation); one needed graphviz installed; four are the platform-bound ones above. That is the finding worth keeping:

- **F42. Faithful SWE-bench on a developer machine is a dependency-drift problem.** Nothing in the task source needed changing to make the agent's side work (checkout, prompt, environment, grading passed the first mock run). What failed was reproducing a 2024 environment in 2026 on another OS: dependencies drift between the environment commit and the base commit, the newest setuptools and docutils have removed modules every old Sphinx imports, and pylint's pinned build backend predates editable wheels. Each is a few lines of spec, and each is now recorded with the instance that needed it. Validation before use is not optional: without it, 4 of the 32 candidates would have graded every agent the same way whatever it did (three always wrong, one always right), and six more would have failed correct fixes on Windows-only tests.

## What this slice exercises

These tasks produce the tool outputs the Planner already prices, out of sample for every prior: `test_output` (the agent runs the repository's own tests, with pytest's own suite as the heaviest case), `code` (reads of the source files), `diff` (`git diff` before finishing) and `search`. They do not produce the `doc` or `data` classes, so the document and log results stand as they are; what the pilot tests is whether the test-output and code priors, measured on `suite_fix`, `bug_fix` and `api_changes`, transfer to real repositories. Instance issue texts run from 195 to 24,770 characters (median 1,428), so the prompt itself is a modest context cost; the repositories are 1–3 MB of source.

## Next

1. **Pilot** ([plans/swe-pilot-cc.json](../../plans/swe-pilot-cc.json)): ten instances across the five repository families, C11 (Planner v5) against a same-time baseline, 2 reps, 40 runs. Measures the per-run cost of real repositories before a wider matrix (synthetic runs cost $0.15–0.45; real repositories make the agent read more).
2. Then widen to all validated instances, and add the single-module conditions where the pilot shows a gap.
3. Django (231 of the 500 instances) needs its own test runner and log parser; sympy its own runner. Both are pure Python and would broaden the slice most.

## Reproducing

```bash
prism bench swe fetch pytest-dev__pytest-7432 ...     # from the Hugging Face dataset into the package
prism bench swe validate                              # all fetched instances; records what holds here
prism bench swe list
prism bench run --mock --tasks swe_pallets__flask-5014 --conditions C0_baseline --out %LOCALAPPDATA%\prism\swe\mock
prism bench run --plan plans/swe-pilot-cc.json --out runs/swe
```

The first run of an instance clones its repository's mirror (`%LOCALAPPDATA%\prism\swe\repos`) and builds its environment; later runs reuse both. `--out` must be short (under about 150 characters with the run id): the agent's tools and the instance's Python see plain Windows paths.
